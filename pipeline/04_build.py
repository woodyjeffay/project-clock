"""Merge per-source records into the site's data files.

Inputs : data/interim/pins_projects.json, data/interim/gmpp_projects.json
Outputs: site/data/projects.json  (common schema, one record per project)
         site/data/meta.json      (build info, sources, counts, caveat labels)

Common schema (all sources):
  id, source, source_ref, name, sector, sector_label, infrastructure, region, lat, lon,
  status, status_label, live, baseline_date, baseline_type, baseline_label,
  forecast_date, delay_days, delay_running, delay_asof, time_in_stage_days,
  blocker, blocker_evidence, blocker_evidence_url, blocker_evidence_date,
  cost_m, owner, history[{snapshot_date, forecast_date, status, note}], source_url,
  flags, detail{...source-specific}
A running delay keeps growing after delay_asof (the site ticks it forward);
a non-running delay is a fixed slip as published.
"""
from __future__ import annotations

import json
import re
from collections import Counter

import config

PINS = config.INTERIM / "pins_projects.json"
GMPP = config.INTERIM / "gmpp_projects.json"
REPD = config.INTERIM / "repd_enriched.json"
TEC = config.INTERIM / "tec_projects.json"
GMPP_REVIEW = config.CLASSIFIED / "gmpp_blockers_review.csv"
REPD_MIN_MW = 50
TEC_MIN_MW = 50
OUT = config.SITE_DATA / "projects.json"
META = config.SITE_DATA / "meta.json"

BASELINE_LABEL = {
    "statutory_deadline": "Statutory deadline (Planning Act 2008)",
    "applicant_forecast": "Applicant's published submission date",
    "earlier_published_forecast": "Earliest published end date",
    "contracted_connection_date": "Contracted grid connection date (TEC register)",
}
PINS_STAGE_LABEL = {"acceptance": "acceptance decision", "examination": "close of examination",
                    "recommendation": "recommendation", "decision": "decision", "submission": "application"}
PINS_LIVE = {"acceptance", "pre_examination", "examination", "recommendation", "decision",
             "redetermination", "pre_application"}
STATUS_LABEL = {
    "pre_application": "Pre-application", "acceptance": "Acceptance", "pre_examination": "Pre-examination",
    "examination": "Examination", "recommendation": "Recommendation", "decision": "Awaiting decision",
    "redetermination": "Redetermination after court ruling", "decided": "Decided",
    "withdrawn": "Withdrawn", "consent_revoked": "Consent revoked",
    "removed_from_register": "No longer on register",
    "in_portfolio": "In Major Projects Portfolio", "left_portfolio": "Left portfolio",
    "in_planning": "Planning application submitted", "appeal": "Planning appeal lodged",
    "awaiting_construction": "Consented, awaiting construction", "under_construction": "Under construction",
    "tec_scoping": "Grid queue: scoping", "tec_awaiting_consents": "Grid queue: awaiting consents",
    "tec_consents_approved": "Grid queue: consents approved", "tec_under_construction": "Grid queue: under construction",
}
TEC_STATUS = {"Scoping": "tec_scoping", "Awaiting Consents": "tec_awaiting_consents",
              "Consents Approved": "tec_consents_approved", "Under Construction/Commissioning": "tec_under_construction"}
SECTOR_LABEL = {
    "energy": "Energy", "transport": "Transport", "water": "Water", "waste": "Waste",
    "business_commercial": "Business & commercial",
    "Infrastructure and Construction": "Gov. infrastructure & construction",
    "Military Capability": "Gov. military capability",
    "Information and Communications Technology (ICT)": "Gov. ICT",
    "ICT": "Gov. ICT",
    "Government Transformation and Service Delivery": "Gov. transformation & services",
    "solar": "Solar", "onshore_wind": "Onshore wind", "offshore_wind": "Offshore wind",
    "storage": "Energy storage", "other_renewables": "Other renewables", "grid_queue": "Grid connections",
}
GMPP_CATEGORY_NORMAL = {"ICT": "Information and Communications Technology (ICT)"}


def money(s) -> float | None:
    if s is None:
        return None
    t = str(s).replace(",", "").replace("£", "").strip()
    try:
        return round(float(t), 2)
    except ValueError:
        return None


def from_pins(p: dict) -> dict:
    stage = p.get("baseline_stage")
    label = BASELINE_LABEL.get(p.get("baseline_type"), None)
    if label and stage and p["baseline_type"] == "statutory_deadline":
        label = f"Statutory deadline for {PINS_STAGE_LABEL.get(stage, stage)}"
    hist = [{"snapshot_date": h["snapshot_date"], "forecast_date": h["forecast_date"],
             "status": h["status"], "note": None} for h in p["history"]]
    live = p["status"] in PINS_LIVE
    return {
        "id": p["id"], "source": "pins", "source_ref": p["source_ref"], "name": p["name"].strip(),
        "sector": p["sector"], "sector_label": SECTOR_LABEL.get(p["sector"], p["sector"]),
        "subsector": p.get("subsector"), "infrastructure": True,
        "region": p.get("region"), "lat": p.get("lat"), "lon": p.get("lon"),
        "status": p["status"], "status_label": STATUS_LABEL.get(p["status"], p["status"]), "live": live,
        "baseline_date": p.get("baseline_date"), "baseline_type": p.get("baseline_type"), "baseline_label": label,
        "forecast_date": p.get("forecast_date"), "delay_days": p.get("delay_days"),
        "delay_running": bool(p.get("delay_running")), "delay_asof": p["asof"],
        "time_in_stage_days": p.get("time_in_stage_days"),
        "blocker": p.get("blocker"), "blocker_evidence": p.get("blocker_evidence"),
        "blocker_evidence_url": p.get("blocker_evidence_url"),
        "blocker_evidence_date": p.get("blocker_evidence_date"),
        "status_evidence": p.get("status_evidence"),
        "cost_m": None, "owner": p.get("applicant"),
        "history": hist, "source_url": p["source_url"], "flags": p.get("flags", []),
        "detail": {
            "stages": p.get("stages"), "dates": p.get("dates"),
            "total_overrun_days": p.get("total_overrun_days"),
            "anticipated_submission": p.get("anticipated_submission_raw"),
            "blocker_rule_based": p.get("blocker_rule_based"),
            "location": p.get("location"),
        },
    }


def from_gmpp(p: dict) -> dict:
    cat = GMPP_CATEGORY_NORMAL.get(p.get("sector"), p.get("sector"))
    hist = []
    for h in p["history"]:
        note = None
        if h["forecast_kind"] == "exempt":
            note = "End date withheld (FOI exemption)"
        elif h["forecast_kind"] == "planning_stage":
            note = "At planning stage: no end date"
        elif h["forecast_kind"] == "range":
            note = f"Range: low {h.get('low') or '?'}, high {h.get('high') or '?'} (mid shown)"
        elif h["forecast_kind"] in ("not_provided", "blank"):
            note = "No end date published"
        hist.append({"snapshot_date": h["snapshot_date"], "forecast_date": h["forecast_date"],
                     "status": h["status"], "note": note, "dca": h.get("dca")})
    if p["status"] == "left_portfolio":
        hist.append({"snapshot_date": None, "forecast_date": None, "status": "left_portfolio",
                     "note": f"Not in editions after {p['last_edition']}"})
    bsrc = p.get("baseline_source") or {}
    label = None
    if p.get("baseline_date"):
        label = (f"End date in the {bsrc.get('edition', '')[:7]} edition" if bsrc.get("type") == "published_end_date"
                 else f"Earlier end date quoted in the {bsrc.get('edition', '')[:7]} narrative")
    return {
        "id": p["id"], "source": "gmpp", "source_ref": p["source_ref"], "name": p["name"].strip(),
        "sector": cat, "sector_label": SECTOR_LABEL.get(cat, cat or "Gov. (uncategorised)"),
        "subsector": None, "infrastructure": cat == "Infrastructure and Construction",
        "region": None, "lat": None, "lon": None,
        "status": p["status"], "status_label": STATUS_LABEL[p["status"]], "live": p["status"] == "in_portfolio",
        "baseline_date": p.get("baseline_date"), "baseline_type": p.get("baseline_type"), "baseline_label": label,
        "forecast_date": p.get("forecast_date"), "delay_days": p.get("delay_days"),
        "delay_running": False, "delay_asof": p.get("forecast_edition") or p["last_edition"],
        "time_in_stage_days": None,
        "blocker": p.get("blocker"), "blocker_evidence": p.get("blocker_evidence"),
        "blocker_evidence_url": None, "blocker_evidence_date": None, "status_evidence": None,
        "cost_m": money(p.get("cost_m")), "owner": p.get("department"),
        "history": hist, "source_url": p["source_url"], "flags": p.get("flags", []),
        "detail": {
            "department": p.get("department"), "dca": p.get("dca"),
            "source_ids": p.get("source_ids"), "first_edition": p["first_edition"],
            "last_edition": p["last_edition"], "editions": p["editions"],
            "baseline_source": bsrc, "baseline_reset": p.get("baseline_reset"),
            "first_published_end_date": p.get("first_published_end_date"),
            "schedule_narrative_latest": (p.get("schedule_narrative_latest") or "")[:1500] or None,
            "narrative_slips": [{k: s[k] for k in ("edition", "from", "to", "days", "quote")}
                                for s in p.get("narrative_slips", [])],
            "source_file": p.get("source_file"),
        },
    }


def load_gmpp_review() -> dict[str, dict]:
    """Hand-reviewed narrative classifications. Only rows with a decision are used:
    'accept' = take the proposed blocker; a blocker name = accept with that tag; 'reject' = ignore."""
    if not GMPP_REVIEW.exists():
        return {}
    import csv
    out = {}
    with GMPP_REVIEW.open(newline="") as f:
        for r in csv.DictReader(f):
            d = (r.get("decision") or "").strip()
            if not d or d == "reject" or r["proposed_blocker"] == "INVALID_QUOTE":
                continue
            blocker = r["proposed_blocker"] if d == "accept" else d
            if blocker not in config.BLOCKERS:
                raise ValueError(f"{r['id']}: review decision {d!r} is not accept/reject/a blocker")
            if blocker != "unknown" and not r["quote"]:
                raise ValueError(f"{r['id']}: accepted blocker without a quote")
            out[r["id"]] = {**r, "blocker": blocker}
    return out


def from_repd(r: dict) -> dict:
    hist = [{"snapshot_date": h["snapshot_date"], "forecast_date": None, "status": h["status"],
             "note": f"REPD {h['edition']}: {h['status']} since {h['stage_start'] or 'unknown date'}"} for h in r["history"]]
    region = r.get("region") if r.get("region") not in (None, "", r.get("country")) else r.get("country")
    return {
        "id": f"repd:{r['ref']}", "source": "repd", "source_ref": r["ref"], "name": r["name"],
        "sector": r["sector"], "sector_label": SECTOR_LABEL.get(r["sector"], r["sector"]),
        "subsector": r["technology"], "infrastructure": True,
        "region": region, "lat": r.get("lat"), "lon": r.get("lon"),
        "status": r["status"], "status_label": STATUS_LABEL[r["status"]], "live": True,
        # No promised date exists in REPD: no baseline, no delay. Time in stage only.
        "baseline_date": None, "baseline_type": None, "baseline_label": None,
        "forecast_date": None, "delay_days": None, "delay_running": False, "delay_asof": r["asof"],
        "time_in_stage_days": r.get("time_in_stage_days"), "stage_start": r.get("stage_start"),
        "blocker": r["blocker"], "blocker_evidence": r.get("blocker_evidence"),
        "blocker_evidence_url": None, "blocker_evidence_date": None, "status_evidence": None,
        "cost_m": None, "owner": r.get("operator"), "capacity_mw": r.get("capacity_mw"),
        "history": hist,
        "source_url": "https://www.gov.uk/government/publications/renewable-energy-planning-database-quarterly-extract",
        "flags": r.get("flags", []),
        "detail": {
            "technology": r["technology"], "capacity_mw": r.get("capacity_mw"), "status_detail": r.get("status_detail"),
            "stage_start_field": r.get("stage_start_field"), "planning_authority": r.get("planning_authority"),
            "planning_reference": r.get("planning_reference"), "appeal_reference": r.get("appeal_reference"),
            "county": r.get("county"), "country": r.get("country"), "dates": r.get("dates"),
            "tec_match": r.get("tec_match"), "edition": r.get("edition"),
            "record_last_updated": r.get("record_last_updated"),
        },
    }


def from_tec(t: dict) -> dict:
    asof = t["latest_edition"]
    conn = t["first_unbuilt_connection_date"]
    base = t["first_unbuilt_baseline"]
    running = bool(conn and conn < asof)
    if running:
        btype, bdate, delay = "contracted_connection_date", conn, (
            __import__("datetime").date.fromisoformat(asof) - __import__("datetime").date.fromisoformat(conn)).days
    elif base and t["slip_days"] is not None:
        btype, bdate, delay = "earlier_published_forecast", base, t["slip_days"]
    else:
        btype, bdate, delay = None, None, None
    label = ("Contracted connection date (TEC register)" if btype == "contracted_connection_date"
             else "Earliest connection date in any archived TEC register" if btype else None)
    blocker, ev = None, None
    if delay and delay > 0:
        blocker = "grid_connection" if not running else "unknown"
        ev = (f"TEC register {asof}: first unbuilt stage contracted from {conn}"
              + (f", earliest archived date {base}" if base and base != conn else "")
              + f"; status {t['status']}")
    hist = [{"snapshot_date": h["edition"], "forecast_date": h["effective_from"], "status": t["status"], "note": None}
            for s_ in t["stages"][:1] for h in s_["history"]]
    status = TEC_STATUS.get(t["status"], "tec_scoping")
    return {
        "id": f"tec:{t['project_id']}", "source": "tec", "source_ref": t["project_id"], "name": t["name"],
        "sector": "grid_queue", "sector_label": SECTOR_LABEL["grid_queue"],
        "subsector": t.get("plant_type"), "infrastructure": True,
        "region": {"SPT": "Scotland", "SHET": "Scotland"}.get(t.get("host_to") or "", None),
        "lat": None, "lon": None,
        "status": status, "status_label": STATUS_LABEL[status],
        "live": t.get("in_latest", True),  # dropped from the latest register = no longer queued
        "baseline_date": bdate, "baseline_type": btype, "baseline_label": label,
        "forecast_date": None if running else conn, "delay_days": delay, "delay_running": running,
        "delay_asof": asof, "time_in_stage_days": None,
        "blocker": blocker, "blocker_evidence": ev, "blocker_evidence_url": None, "blocker_evidence_date": None,
        "status_evidence": None, "cost_m": None, "owner": t.get("customer"), "capacity_mw": t.get("capacity_mw"),
        "history": hist, "source_url": "https://www.neso.energy/data-portal/transmission-entry-capacity-tec-register",
        "flags": (["connection_date_passed_not_built"] if running else [])
                 + (["single_snapshot"] if t["editions_seen"] < 2 else [])
                 + (["stage_restructured"] if t.get("slip_basis") == "stage_restructured" else [])
                 + ([] if t.get("in_latest", True) else ["left_register"]),
        "detail": {"connection_site": t.get("connection_site"), "host_to": t.get("host_to"), "gate": t.get("gate"),
                   "agreement_type": t.get("agreement_type"), "plant_type": t.get("plant_type"),
                   "stages": t["stages"], "editions_seen": t["editions_seen"]},
    }


def detail_name(pid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", pid)


def main() -> int:
    pins = [from_pins(p) for p in json.loads(PINS.read_text())]
    gmpp = [from_gmpp(p) for p in json.loads(GMPP.read_text())]
    review = load_gmpp_review()
    for p in gmpp:
        if (r := review.get(p["id"])) and p["status"] == "in_portfolio":
            p["blocker"] = r["blocker"]
            # A changed tag uses the reviewer's own quote; "unknown" carries no quote.
            quote = (r.get("agent_quote") or r["quote"]) if r["decision"] != "accept" else r["quote"]
            p["blocker_evidence"] = (quote or None) if r["blocker"] != "unknown" else None
            field, _, ed = (r["field"] or "").partition("@")
            p["blocker_evidence_date"] = ed or None
            p["blocker_evidence_source"] = {"schedule_narrative": "Schedule narrative",
                                            "dca_commentary": "Delivery confidence commentary"}.get(field, field)
            p["detail"]["blocker_review"] = {k: r.get(k) for k in ("method", "confidence", "rationale", "decision", "reviewer_note")}
            p["detail"]["blocker_review"]["by_hand"] = "not checked by hand" not in (r.get("reviewer_note") or "")
    repd = [from_repd(r) for r in json.loads(REPD.read_text()) if (r["capacity_mw"] or 0) >= REPD_MIN_MW] if REPD.exists() else []
    tec = [from_tec(t) for t in json.loads(TEC.read_text())
           if (t["capacity_mw"] or 0) >= TEC_MIN_MW and t["status"] != "Built"] if TEC.exists() else []
    projects = pins + gmpp + repd + tec
    ids = Counter(p["id"] for p in projects)
    assert not [i for i, n in ids.items() if n > 1], "duplicate ids"
    for p in projects:
        if p["blocker"] and p["blocker"] not in config.BLOCKERS:
            raise ValueError(f"{p['id']}: blocker {p['blocker']} not in fixed set")
        if p["delay_days"] is not None and not p["baseline_type"]:
            raise ValueError(f"{p['id']}: delay without a baseline")
        # Every non-unknown blocker must carry evidence.
        if p["blocker"] and p["blocker"] != "unknown" and not p["blocker_evidence"]:
            raise ValueError(f"{p['id']}: blocker without evidence")

    snapshots = {
        "pins": max(p["delay_asof"] for p in pins),
        "gmpp": max(p["delay_asof"] for p in gmpp),
        **({"repd": max(p["delay_asof"] for p in repd)} if repd else {}),
        **({"tec": max(p["delay_asof"] for p in tec)} if tec else {}),
        **({"tec_first": min(h["snapshot_date"] for p in tec for h in p["history"] if h["snapshot_date"])} if tec else {}),
    }
    meta = {
        "built_at": config.now().isoformat(timespec="seconds"),
        "snapshots": snapshots,
        "counts": {
            "projects": len(projects),
            "by_source": dict(Counter(p["source"] for p in projects)),
            "live": sum(p["live"] for p in projects),
            "live_late": sum(1 for p in projects if p["live"] and (p["delay_days"] or 0) > 0),
        },
        "blockers": config.BLOCKERS,
        "baseline_labels": BASELINE_LABEL,
        "sources": {
            "pins": {"name": "Planning Inspectorate: national infrastructure projects (England & Wales)",
                     "url": config.SOURCES["pins"]["url"]},
            "gmpp": {"name": "Government Major Projects Portfolio (NISTA, formerly IPA)",
                     "url": "https://www.gov.uk/government/collections/major-projects-data"},
            "repd": {"name": "Renewable Energy Planning Database (DESNZ), projects of 50 MW and over",
                     "url": "https://www.gov.uk/government/publications/renewable-energy-planning-database-quarterly-extract"},
            "tec": {"name": "NESO Transmission Entry Capacity register (grid connection queue), 50 MW and over",
                    "url": "https://www.neso.energy/data-portal/transmission-entry-capacity-tec-register"},
        },
        "gmpp_reviewed_blockers": len(review),
    }
    config.SITE_DATA.mkdir(parents=True, exist_ok=True)
    # Lean list for the main view; per-project detail loaded on the project page.
    detail_dir = config.SITE_DATA / "detail"
    detail_dir.mkdir(exist_ok=True)
    for old_file in detail_dir.glob("*.json"):  # generated output, rebuilt every run
        old_file.unlink()
    lean = []
    for p in projects:
        d = {**p}
        detail = d.pop("detail")
        d["detail_file"] = f"detail/{detail_name(p['id'])}.json"
        full = {**p, "history": p["history"], "detail": detail}
        (detail_dir / f"{detail_name(p['id'])}.json").write_text(
            json.dumps(full, ensure_ascii=False, separators=(",", ":")) + "\n")
        d["history"] = [[h["snapshot_date"], h["forecast_date"]] for h in p["history"]]
        d.pop("blocker_evidence", None) if d["blocker"] == "unknown" else None
        lean.append(d)
    OUT.write_text(json.dumps(lean, ensure_ascii=False, separators=(",", ":")) + "\n")
    META.write_text(json.dumps(meta, indent=1, ensure_ascii=False) + "\n")
    kb = OUT.stat().st_size / 1024
    print(f"wrote {len(projects)} projects ({kb:.0f} KB) -> {OUT.relative_to(config.ROOT)}")
    print(json.dumps(meta["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
