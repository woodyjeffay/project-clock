"""Normalise the Planning Inspectorate NSIP register and compute statutory-deadline delays.

Inputs : every archived snapshot of data/raw/pins/*/applications.csv (oldest first)
         data/manual/pins_overrides.csv (hand-curated status/blocker with quoted evidence)
Outputs: data/interim/pins_projects.json  one record per project (common schema + extras)
         data/interim/pins_stages.csv      one row per project × statutory stage

Delay definitions (all measured against a statutory deadline, Planning Act 2008)
  acceptance      Date of application      + 28 days    -> Date application accepted
  examination     Date Examination started + 6 months   -> Date Examination closed
  recommendation  Date Examination closed  + 3 months   -> Date of recommendation
  decision        Date of recommendation   + 3 months   -> Date of decision
Each stage: days_vs_deadline = (end or as-of date) - deadline  (negative = early)
            overrun_days     = max(0, days_vs_deadline)
A stage still in progress is measured against the snapshot date ("running").

Caveat: the Secretary of State can lawfully extend the decision deadline by written
ministerial statement; such extensions are NOT in the CSV, so an extended decision
still shows as an overrun of the *statutory default*. Extended deadlines come in phase 2.

Pre-application projects have no statutory clock. Where the applicant's published
"Anticipated submission period" has already passed, we report the overrun against
that published forecast (baseline_type = "applicant_forecast").
"""
from __future__ import annotations

import calendar
import csv
import io
import json
import re
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

import config
import snapshot as snap

SRC = "pins"
PROJECT_URL = "https://national-infrastructure-consenting.planninginspectorate.gov.uk/projects/{ref}"
OUT_PROJECTS = config.INTERIM / "pins_projects.json"
OUT_STAGES = config.INTERIM / "pins_stages.csv"
OUT_CROSSCHECK = config.INTERIM / "pins_crosscheck.json"

COL = {
    "ref": "Project reference",
    "name": "Project name",
    "applicant": "Applicant name",
    "type": "Application type",
    "region": "Region",
    "location": "Location",
    "gps": "GPS co-ordinates",
    "stage": "Stage",
    "description": "Description",
    "anticipated": "Anticipated submission period",
    "applied": "Date of application",
    "accepted": "Date application accepted",
    "exam_start": "Date Examination started",
    "exam_close_anticipated": "Examining Authority's anticipated close of examination",
    "exam_close": "Date Examination closed",
    "recommended": "Date of recommendation",
    "decided": "Date of decision",
    "withdrawn": "Date withdrawn",
}
DATE_FIELDS = ["applied", "accepted", "exam_start", "exam_close_anticipated",
               "exam_close", "recommended", "decided", "withdrawn"]

# (stage key, start field, end field, (months, days) limit, register Stage value while running)
STAGES = [
    ("acceptance",     "applied",    "accepted",    (0, config.PINS_DEADLINES["acceptance_days"]), "Acceptance"),
    ("examination",    "exam_start", "exam_close",  (config.PINS_DEADLINES["examination_months"], 0), "Examination"),
    ("recommendation", "exam_close", "recommended", (config.PINS_DEADLINES["recommendation_months"], 0), "Recommendation"),
    ("decision",       "recommended", "decided",    (config.PINS_DEADLINES["decision_months"], 0), "Decision"),
]
STAGE_BLOCKER = {"acceptance": "planning_consent", "examination": "planning_consent",
                 "recommendation": "planning_consent", "decision": "ministerial_decision"}

STATUS = {
    "Pre-application": "pre_application", "Acceptance": "acceptance",
    "Pre-examination": "pre_examination", "Examination": "examination",
    "Recommendation": "recommendation", "Decision": "decision",
    "Post-decision": "decided", "Withdrawn": "withdrawn",
}

SECTOR = {  # application-type code prefix -> sector
    "EN": "energy", "TR": "transport", "WA": "water", "WW": "water",
    "WS": "waste", "BC": "business_commercial",
}


# ---------------------------------------------------------------- helpers
def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def deadline(start: date, limit: tuple[int, int]) -> date:
    months, days = limit
    return add_months(start, months) + timedelta(days=days)


def parse_iso(s: str) -> date | None:
    s = (s or "").strip()
    return date.fromisoformat(s) if s else None


def parse_gps(s: str) -> tuple[float | None, float | None]:
    """'lon, lat' with an optional leading apostrophe (an Excel guard on negatives)."""
    s = (s or "").strip().lstrip("'")
    if not s:
        return None, None
    lon, lat = (float(x) for x in s.split(","))
    if not (49 <= lat <= 61 and -9 <= lon <= 3):  # sanity: GB bounding box
        return None, None
    return round(lat, 6), round(lon, 6)


MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS |= {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
MONTHS["sept"] = 9
QUARTER_END = {1: 3, 2: 6, 3: 9, 4: 12}
SEASON_END = {"spring": 5, "summer": 8, "autumn": 11, "winter": 2}


def end_of_month(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def parse_anticipated(s: str) -> date | None:
    """Latest date implied by a free-text period, e.g. 'Q1 2023' -> 2023-03-31,
    'between January and March 2024' -> 2024-03-31, 'April 2027' -> 2027-04-30.
    Returns None when the text is not confidently parseable."""
    t = (s or "").strip().lower()
    if not t:
        return None
    years = [int(y) for y in re.findall(r"\b(20\d\d)\b", t)]
    if not years:
        return None
    y = max(years)
    if m := re.findall(r"\bq([1-4])\b", t):
        return end_of_month(y, QUARTER_END[max(int(q) for q in m)])
    months = [MONTHS[w] for w in re.findall(r"[a-z]+", t) if w in MONTHS]
    if months:
        last = months[-1]  # "between November 2026 and February 2027" -> February
        return end_of_month(y, last)
    seasons = [w for w in re.findall(r"[a-z]+", t) if w in SEASON_END]
    if seasons:
        m_ = SEASON_END[seasons[-1]]
        return end_of_month(y + (1 if seasons[-1] == "winter" else 0), m_)
    if re.fullmatch(r"(?:in |during )?20\d\d(?:\s*[/-]\s*20\d\d)?", t):
        return date(y, 12, 31)
    return None


def load_snapshot(path) -> pd.DataFrame:
    df = pd.read_csv(io.BytesIO(path.read_bytes()), encoding="utf-8-sig", dtype=str, keep_default_na=False)
    # The download ends with footer rows (e.g. a link to the quality guide): no reference.
    df = df[df[COL["ref"]].str.fullmatch(r"[A-Z]{2}\d{5,8}")]
    return df


def load_overrides() -> dict[str, dict]:
    p = config.MANUAL / "pins_overrides.csv"
    if not p.exists():
        return {}
    with p.open(newline="") as f:
        return {r["project_reference"]: r for r in csv.DictReader(f)}


# ---------------------------------------------------------------- core
@dataclass
class Row:
    raw: dict
    asof: date

    def get(self, k: str) -> str:
        return (self.raw.get(COL[k]) or "").strip()

    def d(self, k: str) -> date | None:
        return parse_iso(self.get(k))


def compute_stages(r: Row) -> list[dict]:
    reg_stage = r.get("stage")
    # Only trust a withdrawal date when the register says the project is withdrawn;
    # e.g. TR0510002 carries a withdrawal date that predates its application.
    withdrawn = r.d("withdrawn") if reg_stage == "Withdrawn" else None
    out = []
    for key, start_f, end_f, limit, running_stage in STAGES:
        start = r.d(start_f)
        if not start:
            continue
        due = deadline(start, limit)
        end = r.d(end_f)
        if end:
            state, measured_to = "complete", end
        elif withdrawn:
            state, measured_to = "withdrawn", withdrawn
        elif reg_stage == running_stage:
            state, measured_to = "running", r.asof
        else:
            # Start date present, end missing, register says we're elsewhere: data gap.
            state, measured_to = "data_gap", None
        dvd = (measured_to - due).days if measured_to else None
        out.append({
            "stage": key, "start": start.isoformat(), "deadline": due.isoformat(),
            "end": end.isoformat() if end else None, "state": state,
            "days_taken": (measured_to - start).days if measured_to else None,
            "days_vs_deadline": dvd, "overrun_days": max(0, dvd) if dvd is not None else None,
            "start_field": COL[start_f], "end_field": COL[end_f],
        })
    return out


def stage_evidence(r: Row, s: dict) -> str:
    end = f"{s['end_field']}={s['end']}" if s["end"] else f"no {s['end_field']} as at {r.asof}"
    return (f"Stage={r.get('stage')}; {s['start_field']}={s['start']}; {end}; "
            f"statutory deadline {s['deadline']} ({s['overrun_days']} days over)")


def build_record(r: Row, overrides: dict) -> dict:
    ref = r.get("ref")
    reg_stage = r.get("stage")
    stages = compute_stages(r)
    lat, lon = parse_gps(r.get("gps"))
    type_code = r.get("type")[:4]
    status = STATUS.get(reg_stage, reg_stage.lower() or "unknown")

    running = next((s for s in stages if s["state"] == "running"), None)
    last = stages[-1] if stages else None
    current = running or last
    total_overrun = sum(s["overrun_days"] or 0 for s in stages) if stages else None

    rec = {
        "id": f"pins:{ref}",
        "source": "pins",
        "source_ref": ref,
        "name": r.get("name"),
        "applicant": r.get("applicant"),
        "sector": SECTOR.get(type_code[:2], "other"),
        "subsector": r.get("type")[7:] if len(r.get("type")) > 7 else r.get("type"),
        "application_type_code": type_code or None,
        "region": r.get("region") or None,
        "regions": [x.strip() for x in r.get("region").split(",") if x.strip()],
        "location": r.get("location") or None,
        "lat": lat, "lon": lon,
        "status": status,
        "register_stage": reg_stage,
        # Headline fields refer to the current (running) stage, else the last stage reached.
        "baseline_date": current["deadline"] if current else None,
        "baseline_type": "statutory_deadline" if current else None,
        "baseline_stage": current["stage"] if current else None,
        "forecast_date": (current["end"] if current else None),
        "delay_days": current["overrun_days"] if current else None,
        "delay_running": bool(running),
        "total_overrun_days": total_overrun,
        "time_in_stage_days": None,
        "blocker": None,
        "blocker_evidence": None,
        "cost_m": None,
        "dates": {k: (r.d(k).isoformat() if r.d(k) else None) for k in DATE_FIELDS},
        "anticipated_submission_raw": r.get("anticipated") or None,
        "stages": stages,
        "asof": r.asof.isoformat(),
        "source_url": PROJECT_URL.format(ref=ref),
        "flags": [],
    }

    # Time in the current register stage, from the date that stage began.
    stage_start_field = {"Acceptance": "applied", "Pre-examination": "accepted", "Examination": "exam_start",
                         "Recommendation": "exam_close", "Decision": "recommended"}.get(reg_stage)
    if stage_start_field and r.d(stage_start_field):
        rec["time_in_stage_days"] = (r.asof - r.d(stage_start_field)).days

    # Pre-application: compare against the applicant's own published forecast.
    if reg_stage == "Pre-application":
        ant = parse_anticipated(r.get("anticipated"))
        rec["anticipated_submission_date"] = ant.isoformat() if ant else None
        if ant:
            rec.update(baseline_date=ant.isoformat(), baseline_type="applicant_forecast",
                       baseline_stage="submission", forecast_date=None,
                       delay_days=max(0, (r.asof - ant).days), delay_running=r.asof > ant)
            if r.asof > ant:
                rec["flags"].append("anticipated_submission_passed")
        elif r.get("anticipated"):
            rec["flags"].append("anticipated_submission_unparsed")

    # Rule-based blocker.
    if reg_stage == "Withdrawn":
        rec["blocker"] = "left_portfolio_or_cancelled"
        rec["blocker_evidence"] = f"Stage=Withdrawn; Date withdrawn={rec['dates']['withdrawn']}"
    elif running and running["overrun_days"]:
        rec["blocker"] = STAGE_BLOCKER[running["stage"]]
        rec["blocker_evidence"] = stage_evidence(r, running)
    elif stages and total_overrun:
        worst = max(stages, key=lambda s: s["overrun_days"] or 0)
        rec["blocker"] = STAGE_BLOCKER[worst["stage"]]
        rec["blocker_evidence"] = stage_evidence(r, worst)
    elif rec["flags"] and "anticipated_submission_passed" in rec["flags"]:
        rec["blocker"] = "unknown"
        rec["blocker_evidence"] = (f"Stage=Pre-application; Anticipated submission period="
                                   f"'{r.get('anticipated')}' has passed as at {r.asof}")

    # Data-quality flags.
    if any(s["state"] == "data_gap" for s in stages):
        rec["flags"].append("missing_stage_end_date")
    seq = [r.d(k) for k in ("applied", "accepted", "exam_start", "exam_close", "recommended", "decided")]
    seq = [x for x in seq if x]
    if seq != sorted(seq):
        rec["flags"].append("dates_out_of_order")
    if r.get("withdrawn") and reg_stage != "Withdrawn":
        rec["flags"].append("withdrawn_date_conflicts_stage")
    if lat is None and r.get("gps"):
        rec["flags"].append("gps_unparsed")

    # Hand-reviewed overrides (data/manual/pins_overrides.csv), each with a verbatim quote.
    # `blocker` explains the delay we measured; `status` is the project's current state.
    # Blank columns leave the rule-based value in place.
    if ov := overrides.get(ref):
        ev = snap.latest_for_key(SRC, ov["evidence_snapshot_key"]) if ov.get("evidence_snapshot_key") else None
        src = {"evidence_url": ov["evidence_url"], "evidence_snapshot": ev["path"] if ev else None}
        if ov.get("status"):
            rec["status"] = ov["status"]
            if ov.get("status_evidence"):
                rec["status_evidence"] = {"quote": ov["status_evidence"],
                                          "date": ov.get("status_evidence_date") or None, **src}
        if ov.get("blocker"):
            assert ov["blocker"] in config.BLOCKERS, ov["blocker"]
            assert ov.get("blocker_evidence"), f"{ref}: blocker override without a quote"
            rec["blocker_rule_based"] = {"blocker": rec["blocker"], "evidence": rec["blocker_evidence"]}
            rec["blocker"] = ov["blocker"]
            rec["blocker_evidence"] = ov["blocker_evidence"]
            rec["blocker_evidence_date"] = ov.get("blocker_evidence_date") or None
            rec["blocker_evidence_url"] = src["evidence_url"]
            rec["blocker_evidence_snapshot"] = src["evidence_snapshot"]
        rec["flags"].append("manual_override")
    return rec


def history_state(rec: dict) -> dict:
    return {"status": rec["status"], "forecast_date": rec["baseline_date"], "dates": rec["dates"],
            "anticipated_submission_raw": rec["anticipated_submission_raw"]}


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    import math
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(a))


def crosscheck(records: list[dict]) -> dict:
    """Compare against planning.data.gov.uk infrastructure-project (beta). Fills lat/lon
    only where PINS has none; never overrides PINS dates or stages."""
    e = snap.latest_for_key("planning_data", "infrastructure-project.csv")
    if not e:
        return {"skipped": "no planning_data snapshot"}
    pd_df = pd.read_csv(config.ROOT / e["path"], dtype=str, keep_default_na=False)
    pdx = {r["reference"]: r for r in pd_df.drop(columns=["geometry"]).to_dict("records")}
    has_geom = set(pd_df.loc[pd_df["geometry"] != "", "reference"])
    ours = {r["source_ref"]: r for r in records}
    stage_mismatch, far, start_mismatch, filled = [], [], [], []
    for ref, r in ours.items():
        o = pdx.get(ref)
        if not o:
            continue
        r["has_boundary_geometry"] = ref in has_geom
        their_stage = o["infrastructure-project-decision"]
        if their_stage and their_stage != r["register_stage"].lower():
            stage_mismatch.append({"ref": ref, "pins": r["register_stage"], "planning_data": their_stage})
        if o["start-date"] and r["dates"]["applied"] and o["start-date"] != r["dates"]["applied"]:
            start_mismatch.append({"ref": ref, "pins_applied": r["dates"]["applied"], "planning_data_start": o["start-date"]})
        m = re.match(r"POINT \(([-\d.]+) ([-\d.]+)\)", o["point"])
        if m:
            lon, lat = float(m.group(1)), float(m.group(2))
            if r["lat"] is None:
                r["lat"], r["lon"] = round(lat, 6), round(lon, 6)
                r["flags"].append("coords_from_planning_data")
                filled.append(ref)
            else:
                km = haversine_km(r["lat"], r["lon"], lat, lon)
                if km > 5:
                    far.append({"ref": ref, "km": round(km, 1)})
    return {
        "planning_data_snapshot": e["path"],
        "pins_projects": len(ours), "planning_data_rows": len(pdx),
        "matched": len(ours.keys() & pdx.keys()),
        "only_in_pins": sorted(ours.keys() - pdx.keys()),
        "only_in_planning_data": sorted(pdx.keys() - ours.keys()),
        "stage_mismatch": stage_mismatch,
        "start_date_vs_application_date_mismatch": start_mismatch,
        "point_more_than_5km_apart": sorted(far, key=lambda x: -x["km"]),
        "coords_filled_from_planning_data": filled,
        "with_boundary_geometry": len(has_geom & ours.keys()),
    }


def main() -> int:
    snaps = [e for e in snap.read_manifest(SRC) if e["key"] == "applications.csv"]
    if not snaps:
        raise SystemExit("no pins snapshots; run 01_fetch_pins.py")
    overrides = load_overrides()

    # Replay every distinct snapshot (and every 'unchanged' sighting date) oldest first.
    history: dict[str, list[dict]] = {}
    latest: dict[str, dict] = {}
    seen_in_latest: set[str] = set()
    cache: dict[str, pd.DataFrame] = {}
    sighting_dates = sorted({(e["fetched_at"][:10], e["path"]) for e in snaps})
    for i, (day, path) in enumerate(sighting_dates):
        if path not in cache:
            cache[path] = load_snapshot(config.ROOT / path)
        asof = date.fromisoformat(day)
        refs = set()
        for raw in cache[path].to_dict("records"):
            rec = build_record(Row(raw, asof), overrides)
            ref = rec["source_ref"]
            refs.add(ref)
            st = history_state(rec)
            h = history.setdefault(ref, [])
            if not h or {k: v for k, v in h[-1].items() if k != "snapshot_date"} != st:
                h.append({"snapshot_date": day, **st})
            latest[ref] = rec
        if i == len(sighting_dates) - 1:
            seen_in_latest = refs

    records = []
    for ref, rec in sorted(latest.items()):
        if ref not in seen_in_latest:  # dropped from the register: keep in the archive
            rec["status"] = "removed_from_register"
            rec["flags"].append("removed_from_register")
        rec["history"] = [{"snapshot_date": h["snapshot_date"], "forecast_date": h["forecast_date"],
                           "status": h["status"], "dates": h["dates"]} for h in history[ref]]
        records.append(rec)

    xc = crosscheck(records)
    config.INTERIM.mkdir(parents=True, exist_ok=True)
    OUT_CROSSCHECK.write_text(json.dumps(xc, indent=1) + "\n")
    print("cross-check vs planning.data.gov.uk:", {k: (len(v) if isinstance(v, list) else v)
                                                 for k, v in xc.items() if k != "planning_data_snapshot"})
    OUT_PROJECTS.write_text(json.dumps(records, indent=1, ensure_ascii=False) + "\n")
    with OUT_STAGES.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["source_ref", "name", "register_stage", "stage", "start", "deadline",
                                          "end", "state", "days_taken", "days_vs_deadline", "overrun_days"])
        w.writeheader()
        for rec in records:
            for s in rec["stages"]:
                w.writerow({"source_ref": rec["source_ref"], "name": rec["name"],
                            "register_stage": rec["register_stage"],
                            **{k: s[k] for k in w.fieldnames if k in s}})
    print(f"wrote {len(records)} projects -> {OUT_PROJECTS.relative_to(config.ROOT)}")
    print(f"wrote stages -> {OUT_STAGES.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
