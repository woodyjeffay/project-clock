"""Link GMPP projects across editions and compute end-date history and delay.

Linking, edition by edition (oldest first):
  1. manual crosswalk  data/manual/gmpp_crosswalk.csv  (same / different decisions)
  2. ID                same source ID (GMPP ID / Major Projects ID) as an existing project
  3. name              fuzzy name match against projects seen in the previous 2 editions,
                       same department family, identical number tokens ("Phase 2" ≠ "Phase 3").
                       score >= AUTO_LINK links; REVIEW_MIN..AUTO_LINK goes to a review file.
Outputs:
  data/interim/gmpp_projects.json         one record per linked project (common schema + extras)
  data/interim/gmpp_link_candidates.csv   near-misses to review and add to the crosswalk

Delay (baseline_type = "earlier_published_forecast"):
  baseline = earliest end date published in any edition, or quoted as a previous end
             date in a schedule narrative ("changed from X to Y"), whichever is earlier
  forecast = end date in the latest edition containing the project (Mid of a range)
  delay_days = forecast - baseline  (negative = now earlier than first promised)
"""
from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from datetime import date

import pandas as pd
from rapidfuzz import fuzz

import config
from gmpp_dates import parse_narrative_slips

ROWS = config.INTERIM / "gmpp_rows.csv"
OUT = config.INTERIM / "gmpp_projects.json"
OUT_CANDIDATES = config.INTERIM / "gmpp_link_candidates.csv"
CROSSWALK = config.MANUAL / "gmpp_crosswalk.csv"
RESETS = config.MANUAL / "gmpp_baseline_resets.csv"
OUT_SCOPE = config.INTERIM / "gmpp_scope_change_candidates.csv"
SCOPE_WORDS = re.compile(r"full programme|whole programme|current(?:ly)? approved phase|tranche|phase \d|"
                         r"scope|redefin|now reflects|relates to the|re-?plan|re-?scop", re.I)
SCOPE_JUMP_DAYS = 3 * 365
AUTO_LINK = 90
REVIEW_MIN = 75
LOOKBACK = 2  # editions

DEPT_FAMILY = {
    **{d: "business_energy_science" for d in ["BIS", "BEIS", "DECC", "DESNZ", "DSIT", "DBT"]},
    **{d: "local_government" for d in ["DCLG", "MHCLG", "DLUHC"]},
    **{d: "health" for d in ["DH", "DOH", "DoH", "DoH Capital", "DoH Non Capital", "DHSC"]},
    **{d: "foreign_development" for d in ["FCO", "DFID", "DfID", "FCDO"]},
    **{d: "transport" for d in ["DFT", "DfT", "DEFRA & DFT"]},
    **{d: "education" for d in ["DFE", "DfE"]},
    **{d: "defence" for d in ["MOD", "MoD"]},
    **{d: "justice" for d in ["MOJ", "MoJ"]},
    **{d: "home_office" for d in ["HO", "Disclosure and Barring Service"]},
}
STOP = {"the", "programme", "program", "project", "projects", "and", "of", "for", "&", "phase"}
ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6"}


def family(dept: str) -> str:
    return DEPT_FAMILY.get(dept.strip(), dept.strip().upper())


def name_variants(name: str) -> list[str]:
    """The name plus any '(formerly X)' / '(previously X)' alias, normalised."""
    out = [name]
    for m in re.finditer(r"\((?:formerly|previously|was)\s+([^)]+)\)", name, re.I):
        out.append(m.group(1))
    out.append(re.sub(r"\([^)]*\)", " ", name))
    return list({norm(n) for n in out if norm(n)})


def norm(s: str) -> str:
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    toks = [ROMAN.get(t, t) for t in s.split()]
    return " ".join(t for t in toks if t not in STOP)


def numbers(n: str) -> frozenset[str]:
    return frozenset(re.findall(r"\b\d+\b", n))


def name_score(a: list[str], b: list[str]) -> float:
    best = 0.0
    for x in a:
        for y in b:
            if numbers(x) != numbers(y):
                continue
            best = max(best, fuzz.ratio(x, y), fuzz.token_sort_ratio(x, y))
    return best


def load_crosswalk() -> list[dict]:
    if not CROSSWALK.exists():
        return []
    with CROSSWALK.open(newline="") as f:
        lines = [ln for ln in f if not ln.startswith("#")]
    rows = list(csv.DictReader(lines))
    bad = [r for r in rows if r["decision"] not in ("same", "different")]
    assert not bad, f"crosswalk rows need decision same|different: {bad[:2]}"
    return rows


def slug(s: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", s.lower())).strip("-")[:60]


def norm_id(s: str) -> str:
    """IDs drift in case and department prefix between editions (DH_/DOH_, MoD_/MOD_)."""
    s = s.strip().upper()
    return re.sub(r"^DH_", "DOH_", s)


def link(rows: pd.DataFrame) -> tuple[list[dict], list[dict]]:
    editions = sorted(rows.edition.unique())
    cw = load_crosswalk()
    same = {(r["edition_b"], r["name_b"].strip().lower()): (r["edition_a"], r["name_a"].strip().lower())
            for r in cw if r["decision"] == "same"}
    different = {frozenset([(r["edition_a"], r["name_a"].strip().lower()), (r["edition_b"], r["name_b"].strip().lower())])
                 for r in cw if r["decision"] == "different"}

    entities: list[dict] = []
    by_id: dict[str, int] = {}
    by_edition_name: dict[tuple[str, str], int] = {}
    candidates: list[dict] = []

    for ei, ed in enumerate(editions):
        recs = rows[rows.edition == ed].to_dict("records")
        taken: set[int] = set()
        assigned: dict[int, tuple[int, str]] = {}

        def attach(i: int, ent: int, how: str) -> None:
            assigned[i] = (ent, how)
            taken.add(ent)

        # 1. crosswalk
        for i, r in enumerate(recs):
            key = (ed, r["name"].strip().lower())
            if key in same and same[key] in by_edition_name:
                ent = by_edition_name[same[key]]
                if ent not in taken:
                    attach(i, ent, "crosswalk")
        # 2. ID
        for i, r in enumerate(recs):
            if i in assigned or not r["source_id"]:
                continue
            ent = by_id.get(r["source_id"])
            if ent is not None and ent not in taken:
                attach(i, ent, "id")
        # 3. fuzzy name vs recently-seen entities
        pool = [k for k, e in enumerate(entities) if e["last_ei"] >= ei - LOOKBACK and k not in taken]
        pairs = []
        for i, r in enumerate(recs):
            if i in assigned:
                continue
            rv, rf = name_variants(r["name"]), family(r["department"])
            for k in pool:
                e = entities[k]
                if r["source_id"] and e["ids"] and r["source_id"] not in e["ids"]:
                    need = 95  # both have IDs and they differ: only link near-identical names
                else:
                    need = AUTO_LINK
                fam_ok = rf in e["families"]
                s = name_score(rv, e["variants"])
                if not fam_ok:
                    s -= 10  # cross-department moves need a near-perfect name
                if s >= REVIEW_MIN:
                    pairs.append((s, need, i, k))
        for s, need, i, k in sorted(pairs, reverse=True):
            if i in assigned or k in taken:
                continue
            r, e = recs[i], entities[k]
            pair_key = frozenset([(e["rows"][-1]["edition"], e["rows"][-1]["name"].strip().lower()),
                                  (ed, r["name"].strip().lower())])
            if pair_key in different:
                continue
            if s >= need:
                attach(i, k, f"name:{s:.0f}")
            else:
                candidates.append({"score": round(s, 1), "edition_a": e["rows"][-1]["edition"],
                                   "name_a": e["rows"][-1]["name"], "dept_a": e["rows"][-1]["department"],
                                   "id_a": e["rows"][-1]["source_id"], "edition_b": ed, "name_b": r["name"],
                                   "dept_b": r["department"], "id_b": r["source_id"]})
        # 4. new entities for the rest
        for i, r in enumerate(recs):
            if i not in assigned:
                entities.append({"rows": [], "ids": set(), "variants": [], "families": set(), "last_ei": ei})
                attach(i, len(entities) - 1, "new")
        for i, (k, how) in assigned.items():
            r = recs[i]
            e = entities[k]
            if r["source_id"] and e["ids"] and r["source_id"] not in e["ids"]:
                r["_id_changed"] = True
            if r["source_id"] and by_id.get(r["source_id"], k) != k:
                r["_id_reused"] = True  # source data gives this ID to two different projects
            e["rows"].append({**r, "_link": how})
            e["last_ei"] = ei
            e["variants"] = list(set(e["variants"]) | set(name_variants(r["name"])))
            e["families"].add(family(r["department"]))
            if r["source_id"]:
                e["ids"].add(r["source_id"])
                by_id.setdefault(r["source_id"], k)
            by_edition_name[(ed, r["name"].strip().lower())] = k
    # Drop candidates that ended up linked anyway (e.g. via a later, better pair).
    return entities, candidates


def iso(d: str) -> date | None:
    return date.fromisoformat(d) if d else None


def load_resets() -> dict[str, dict]:
    """Hand-reviewed baseline resets: the project's end date was redefined (e.g. from one
    phase to the whole programme). Baseline is then taken only from that edition on."""
    if not RESETS.exists():
        return {}
    with RESETS.open(newline="") as f:
        rows = list(csv.DictReader(ln for ln in f if not ln.startswith("#")))
    rows = [r for r in rows if r["decision"] == "reset"]
    for r in rows:
        assert r["quote"].strip(), f"baseline reset needs a quote: {r}"
    return {r["source_ref"]: r for r in sorted(rows, key=lambda r: r["edition"])}  # latest reset wins


def build(entities: list[dict], latest_edition: str) -> tuple[list[dict], list[dict]]:
    out, scope_candidates = [], []
    resets = load_resets()
    for e in entities:
        rows = sorted(e["rows"], key=lambda r: r["edition"])
        last = rows[-1]
        ids_in_order = [r["source_id"] for r in rows if r["source_id"]]
        pid = ids_in_order[0] if ids_in_order else f"{slug(rows[0]['name'])}-{rows[0]['edition'][:4]}"

        history, slips = [], []
        for r in rows:
            mdy = r.get("date_order") == "mdy"
            for s in parse_narrative_slips(r["schedule_narrative"], mdy):
                if re.search(r"\bend|complet|clos|finish|deliver", s["quote"], re.I):
                    slips.append({**s, "edition": r["edition"]})
            history.append({
                "snapshot_date": r["edition"],
                "forecast_date": r["end_date"] or None,
                "forecast_kind": r["end_kind"],
                "forecast_raw": r["end_raw"] if r["end_kind"] not in ("date",) else None,
                "low": r["end_low"] or None, "high": r["end_high"] or None,
                "status": "in_portfolio",
                "dca": r["dca"] or r.get("dca_sro") or None,
                "source_id": r["source_id"] or None,
                "name": r["name"], "department": r["department"],
                "link": r["_link"],
            })

        # Large jumps whose narrative talks about phases/scope: candidates for a baseline reset.
        dated = [(h, r) for h, r in zip(history, rows) if h["forecast_date"]]
        for (h0, _), (h1, r1) in zip(dated, dated[1:]):
            jump = (iso(h1["forecast_date"]) - iso(h0["forecast_date"])).days
            m = SCOPE_WORDS.search(r1["schedule_narrative"] or "")
            if jump > SCOPE_JUMP_DAYS and m:
                i = m.start()
                scope_candidates.append({
                    "source_ref": pid, "name": last["name"], "edition": h1["snapshot_date"],
                    "from": h0["forecast_date"], "to": h1["forecast_date"], "jump_days": jump,
                    "narrative_excerpt": (r1["schedule_narrative"] or "")[max(0, i - 200): i + 250].replace("\n", " ")})

        reset = resets.get(pid)
        since = reset["edition"] if reset else ""
        published = [(iso(h["forecast_date"]), h["snapshot_date"]) for h in history
                     if h["forecast_date"] and h["snapshot_date"] >= since]
        # Narrative 'from' dates in the reset edition itself describe the old definition.
        quoted = [(iso(s["from"]), s["edition"], s) for s in slips
                  if 2000 <= int(s["from"][:4]) <= 2100 and s["edition"] > since if reset] if reset else \
                 [(iso(s["from"]), s["edition"], s) for s in slips if 2000 <= int(s["from"][:4]) <= 2100]
        baseline = baseline_src = None
        if published:
            baseline, b_ed = min(published)
            baseline_src = {"type": "published_end_date", "edition": b_ed}
        for d, ed, s in quoted:
            if baseline is None or d < baseline:
                baseline, baseline_src = d, {"type": "schedule_narrative", "edition": ed, "quote": s["quote"]}

        in_latest = last["edition"] == latest_edition
        current = next((h for h in reversed(history) if h["forecast_date"]), None)
        forecast = iso(current["forecast_date"]) if current else None
        status = "in_portfolio" if in_latest else "left_portfolio"
        flags = []
        if reset:
            flags.append("baseline_reset")
        if in_latest and last["end_kind"] not in ("date", "range"):
            flags.append(f"latest_end_date_{last['end_kind']}")
        if any(r.get("_id_reused") for r in rows):
            flags.append("source_id_shared_with_another_project")
        if any(r.get("_id_changed") for r in rows):
            flags.append("source_id_changed")
        if any(r["end_note"] == "mid_outside_low_high" for r in rows):
            flags.append("mid_outside_low_high")
        if len({family(r["department"]) for r in rows}) > 1:
            flags.append("moved_department")

        delay = (forecast - baseline).days if (forecast and baseline) else None
        cat = next((r["category"] for r in reversed(rows) if r["category"]), None)
        rec = {
            "id": f"gmpp:{pid}",
            "source": "gmpp",
            "source_ref": pid,
            "source_ids": sorted(set(ids_in_order)),
            "name": last["name"],
            "department": last["department"],
            "sector": cat,  # Annual Report Category (filterable); older editions inherit the latest known
            "region": None, "lat": None, "lon": None,
            "status": status,
            "first_edition": rows[0]["edition"],
            "last_edition": last["edition"],
            "editions": len(rows),
            "baseline_date": baseline.isoformat() if baseline else None,
            "baseline_type": "earlier_published_forecast" if baseline else None,
            "baseline_source": baseline_src,
            "first_published_end_date": next((h["forecast_date"] for h in history if h["forecast_date"]), None),
            "baseline_reset": ({"edition": reset["edition"], "quote": reset["quote"], "note": reset.get("note")}
                               if reset else None),
            "forecast_date": forecast.isoformat() if forecast else None,
            "forecast_edition": current["snapshot_date"] if current else None,
            "delay_days": delay,
            "time_in_stage_days": None,
            "blocker": "left_portfolio_or_cancelled" if status == "left_portfolio" else "unknown",
            "blocker_evidence": (f"Not in any edition after {last['edition']} (last seen in {last['publication']})"
                                 if status == "left_portfolio" else None),
            "cost_m": last["wlc_m"] or None,
            "dca": last["dca"] or last.get("dca_sro") or None,
            "schedule_narrative_latest": last["schedule_narrative"] or None,
            "narrative_slips": slips,
            "history": history,
            "source_url": "https://www.gov.uk/government/collections/major-projects-data",
            "source_file": last["file"],
            "flags": flags,
        }
        out.append(rec)
    return out, scope_candidates


def main() -> int:
    rows = pd.read_csv(ROWS, dtype=str, keep_default_na=False)
    rows["source_id_raw"] = rows["source_id"]
    rows["source_id"] = rows["source_id"].map(norm_id)
    latest = rows.edition.max()
    entities, candidates = link(rows)
    projects, scope_candidates = build(entities, latest)

    ids = [p["id"] for p in projects]
    dup = {i for i in ids if ids.count(i) > 1}
    for p in projects:  # disambiguate rare id collisions (e.g. one ID reused for two projects)
        if p["id"] in dup:
            p["id"] += f"--{slug(p['name'])[:30]}"
            p["flags"].append("id_collision")

    config.INTERIM.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(projects, indent=1, ensure_ascii=False) + "\n")
    linked = {(p["history"][-1]["snapshot_date"], p["history"][-1]["name"]) for p in projects}
    with OUT_CANDIDATES.open("w", newline="") as f:
        cols = ["score", "edition_a", "name_a", "dept_a", "id_a", "edition_b", "name_b", "dept_b", "id_b"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(sorted(candidates, key=lambda c: -c["score"]))
    with OUT_SCOPE.open("w", newline="") as f:
        cols = ["source_ref", "name", "edition", "from", "to", "jump_days", "narrative_excerpt"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(sorted(scope_candidates, key=lambda c: -c["jump_days"]))
    print(f"{len(scope_candidates)} possible scope changes for review -> {OUT_SCOPE.relative_to(config.ROOT)}")
    print(f"{len(rows)} rows -> {len(projects)} projects -> {OUT.relative_to(config.ROOT)}")
    print(f"{len(candidates)} near-miss links for review -> {OUT_CANDIDATES.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
