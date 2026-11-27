"""Join renewables (REPD) to the grid connection queue (NESO TEC) and apply rule-based blockers.

Matching (no shared ID exists):
  name        distinctive tokens after removing generic words; token_set >= 90 and token_sort >= 70
  technology  REPD technology must be compatible with the TEC plant type
  region      TEC transmission owner must fit the REPD country (SPT/SHET <-> Scotland, NGET <-> E&W)
  capacity    within a factor of 2.5 (TEC capacity can include co-located storage)
  confidence  high = all of the above and name token_set >= 95 or operator/customer agree
              medium = passes all gates otherwise (review file only; never used for blockers)

Blocker rules (each with the source fields as evidence):
  Judicial Review date present                         -> legal_challenge
  Application Submitted / Appeal Lodged, decided by ministers (S36, DCO, call-in/recovery)
                                                        -> ministerial_decision
  Application Submitted / Appeal Lodged otherwise       -> planning_consent
  Awaiting Construction + high-confidence TEC match whose first unbuilt connection
  date is more than a year after the snapshot          -> grid_connection
  otherwise                                             -> unknown

Outputs: data/interim/repd_enriched.json, data/interim/repd_tec_matches.csv
"""
from __future__ import annotations

import csv
import json
import re
from datetime import date, timedelta

from rapidfuzz import fuzz, process

import config

REPD = config.INTERIM / "repd_projects.json"
TEC = config.INTERIM / "tec_projects.json"
OUT = config.INTERIM / "repd_enriched.json"
OUT_MATCHES = config.INTERIM / "repd_tec_matches.csv"
MIN_MW = 10

GENERIC = set("""solar farm farms pv park wind windfarm wf energy storage battery batteries bess project projects
ltd limited hybrid scheme development plant station power the and of at mw mwe renewable renewables
photovoltaic onshore offshore array site phase grid substation centre center hub co
system systems facility land near""".split())
TECH_TO_PLANT = {
    "Solar Photovoltaics": ["pv array"],
    "Wind Onshore": ["wind onshore"],
    "Wind Offshore": ["wind offshore"],
    "Battery": ["energy storage"],
    "Pumped Storage Hydroelectricity": ["pump storage", "energy storage", "hydro"],
    "Compressed Air Energy Storage": ["energy storage"],
    "Liquid Air Energy Storage": ["energy storage"],
    "Flywheels": ["energy storage"],
    "Tidal Stream": ["tidal", "wave"], "Tidal Lagoon": ["tidal"], "Shoreline Wave": ["wave"],
    "Large Hydro": ["hydro"], "Small Hydro": ["hydro"],
    "Biomass (dedicated)": ["biomass"], "Biomass (co-firing)": ["biomass"],
    "EfW Incineration": ["waste", "energy from waste", "thermal"],
    "Advanced Conversion Technologies": ["waste", "thermal", "biomass"],
    "Anaerobic Digestion": ["biomass", "waste", "gas"],
    "Landfill Gas": ["gas", "waste"],
    "Hydrogen": ["hydrogen", "electrolys"],
}
HOST_COUNTRY = {"SPT": {"Scotland"}, "SHET": {"Scotland"}, "NGET": {"England", "Wales"}, "OFTO": {"England", "Wales", "Scotland"}}
MINISTERIAL_AUTH = re.compile(r"scottish government|scottish ministers|marine scotland|marine directorate|\bs36\b|secretary of state|desnz|beis|"
                              r"department for energy|planning inspectorate|\bdco\b|\bnsip\b|welsh government|"
                              r"\bdni\b|department for infrastructure", re.I)


NUMWORD = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
           "i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "a": "a", "b": "b", "c": "c"}
DIRECTIONS = {"north", "south", "east", "west", "northern", "southern", "eastern", "western", "upper", "lower",
              "extension", "repowering"}


def tokens(name: str) -> list[str]:
    s = re.sub(r"\([^)]*\)", " ", (name or "").lower())
    s = re.sub(r"(\d+(?:\.\d+)?)\s*mw\b", " ", s)          # capacities are not identity
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return [NUMWORD.get(t, t) for t in s.split() if t not in GENERIC]


def core(name: str) -> str:
    return " ".join(tokens(name))


def identity(name: str) -> tuple[frozenset, frozenset]:
    """Tokens that must agree exactly: numbers/phase letters and compass words."""
    t = tokens(name)
    return (frozenset(x for x in t if re.fullmatch(r"\d+|[abc]", x)),
            frozenset(x for x in t if x in DIRECTIONS))


def org(s: str) -> str:
    s = re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower())
    return " ".join(t for t in s.split() if t not in {"ltd", "limited", "plc", "llp", "uk", "the", "energy", "renewables", "developments", "development"})


def tech_ok(repd_tech: str, plant: str | None) -> bool:
    plant = (plant or "").lower()
    keys = TECH_TO_PLANT.get(repd_tech)
    return bool(keys) and any(k in plant for k in keys)


def match(repd: list[dict], tec: list[dict]) -> tuple[dict[str, dict], list[dict]]:
    cand_r = [r for r in repd if (r["capacity_mw"] or 0) >= MIN_MW and core(r["name"])]
    t_names = [core(t["name"]) for t in tec]
    r_names = [core(r["name"]) for r in cand_r]
    scores = process.cdist(r_names, t_names, scorer=fuzz.token_set_ratio, score_cutoff=90, workers=-1)
    best: dict[str, dict] = {}
    rows: list[dict] = []
    for i, r in enumerate(cand_r):
        for j in scores[i].nonzero()[0]:
            t = tec[j]
            a, b = r_names[i], t_names[j]
            if min(len(a), len(b)) < 4:
                continue
            sort = fuzz.token_sort_ratio(a, b)
            if sort < 70 or identity(r["name"]) != identity(t["name"]):
                continue
            gates = {
                "tech": tech_ok(r["technology"], t["plant_type"]),
                "region": (r["country"] or "") in HOST_COUNTRY.get(t["host_to"] or "", set()),
                "capacity": bool(r["capacity_mw"] and t["capacity_mw"]) and
                            1 / 2.5 <= r["capacity_mw"] / max(t["capacity_mw"], 0.1) <= 2.5,
            }
            if not all(gates.values()):
                continue
            ro, to = org(r["operator"]), org(t["customer"])
            org_agree = bool(ro and to) and fuzz.token_set_ratio(ro, to) >= 85
            setscore = float(scores[i][j])
            cap_close = abs(r["capacity_mw"] - t["capacity_mw"]) <= 0.15 * max(r["capacity_mw"], t["capacity_mw"])
            single = min(len(a.split()), len(b.split())) == 1  # often just a substation/place name
            if single:
                conf = "high" if org_agree or (cap_close and setscore == 100 and sort >= 85) else "medium"
            else:
                conf = "high" if (setscore >= 95 and sort >= 85) or org_agree else "medium"
            score = setscore + 0.3 * sort + (10 if org_agree else 0)
            row = {"repd_ref": r["ref"], "repd_name": r["name"], "repd_operator": r["operator"],
                   "repd_tech": r["technology"], "repd_mw": r["capacity_mw"], "repd_country": r["country"],
                   "repd_status": r["status_raw"],
                   "tec_project_id": t["project_id"], "tec_name": t["name"], "tec_customer": t["customer"],
                   "tec_plant": t["plant_type"], "tec_mw": t["capacity_mw"], "tec_host": t["host_to"],
                   "tec_site": t["connection_site"], "tec_status": t["status"],
                   "tec_first_connection": t["first_unbuilt_connection_date"],
                   "name_set": setscore, "name_sort": sort, "org_agree": org_agree,
                   "confidence": conf, "score": round(score, 1)}
            rows.append(row)
            if r["ref"] not in best or score > best[r["ref"]]["score"]:
                best[r["ref"]] = row
    return best, rows


def blocker(r: dict, m: dict | None, tec_by_id: dict) -> tuple[str, str | None]:
    st = r["status_raw"]
    if r.get("judicial_review"):
        return "legal_challenge", f"REPD Judicial Review field: {r['judicial_review']} (status: {st})"
    if st in ("Application Submitted", "Appeal Lodged"):
        auth = r.get("planning_authority") or ""
        sos = r.get("sos_intervention")
        since = r.get("stage_start")
        if sos or MINISTERIAL_AUTH.search(auth):
            why = f"Secretary of State intervention: {sos}" if sos else f"Planning Authority: {auth}"
            return "ministerial_decision", f"REPD Development Status={st} since {since}; {why}"
        if st == "Appeal Lodged":
            return "planning_consent", (f"REPD Development Status=Appeal Lodged on {r['dates'].get('Appeal Lodged')}"
                                        f"; Appeal Reference={r.get('appeal_reference') or 'not given'}")
        return "planning_consent", f"REPD Development Status=Application Submitted on {since}; Planning Authority: {auth or 'not given'}"
    if st == "Awaiting Construction" and m and m["confidence"] == "high":
        conn = m["tec_first_connection"]
        asof = date.fromisoformat(r["asof"])
        if conn and date.fromisoformat(conn) > asof + timedelta(days=365):
            t = tec_by_id[m["tec_project_id"]]
            return "grid_connection", (
                f"NESO TEC register ({t['latest_edition']}): '{t['name']}' ({t['customer']}) is contracted to connect at "
                f"{t['connection_site']} from {conn} (status: {t['status']}). "
                f"REPD: planning permission granted {r['stage_start']}, awaiting construction.")
    return "unknown", None


def main() -> int:
    repd = json.loads(REPD.read_text())
    tec = json.loads(TEC.read_text())
    tec_by_id = {t["project_id"]: t for t in tec}
    best, rows = match(repd, tec)

    with OUT_MATCHES.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["repd_ref"])
        w.writeheader()
        w.writerows(sorted(rows, key=lambda x: (x["confidence"], -x["score"])))

    for r in repd:
        m = best.get(r["ref"])
        r["tec_match"] = ({k: m[k] for k in ("tec_project_id", "tec_name", "tec_customer", "tec_site", "tec_status",
                                             "tec_first_connection", "tec_mw", "confidence", "name_set", "org_agree")}
                          if m else None)
        r["blocker"], r["blocker_evidence"] = blocker(r, m, tec_by_id)
    OUT.write_text(json.dumps(repd, ensure_ascii=False, indent=0) + "\n")

    from collections import Counter
    big = [r for r in repd if (r["capacity_mw"] or 0) >= 50]
    print(f"candidate REPD >= {MIN_MW} MW: {sum(1 for r in repd if (r['capacity_mw'] or 0) >= MIN_MW)}; "
          f"matched: {len(best)} ({sum(1 for m in best.values() if m['confidence'] == 'high')} high)")
    print(">= 50 MW blockers:", dict(Counter(r["blocker"] for r in big)))
    print(f"-> {OUT.relative_to(config.ROOT)}, {OUT_MATCHES.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
