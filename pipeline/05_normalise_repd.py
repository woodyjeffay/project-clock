"""Normalise the Renewable Energy Planning Database (DESNZ, quarterly).

REPD has no promised dates, so there is NO delay figure here. We report
"time in stage": days since the date the current status began, as at the snapshot.

Inputs : every archived REPD snapshot (key repd.csv), oldest first
Output : data/interim/repd_projects.json   live projects (in planning, awaiting
         construction, under construction) with status history across snapshots

Stage start dates
  Application Submitted   Planning Application Submitted
  Appeal Lodged           Appeal Lodged
  Awaiting Construction   latest of Planning Permission Granted / Appeal Granted /
                          Secretary of State - Granted
  Under Construction      Under Construction
Notes: dates are dd/mm/yyyy; the permission-granted column name has a double space;
coordinates are British National Grid for every country, including Northern Ireland.
"""
from __future__ import annotations

import io
import json
import re
from datetime import date

import pandas as pd
from pyproj import Transformer

import config
import snapshot as snap

SRC = "repd"
OUT = config.INTERIM / "repd_projects.json"
LIVE = {"Application Submitted", "Appeal Lodged", "Awaiting Construction", "Under Construction"}
STATUS = {"Application Submitted": "in_planning", "Appeal Lodged": "appeal",
          "Awaiting Construction": "awaiting_construction", "Under Construction": "under_construction"}
STAGE_START = {
    "Application Submitted": ["Planning Application Submitted"],
    "Appeal Lodged": ["Appeal Lodged"],
    "Awaiting Construction": ["Planning Permission  Granted", "Appeal Granted", "Secretary of State - Granted"],
    "Under Construction": ["Under Construction"],
}
DATE_COLS = ["Planning Application Submitted", "Planning Application Withdrawn", "Planning Permission Refused",
             "Appeal Lodged", "Appeal Withdrawn", "Appeal Refused", "Appeal Granted",
             "Planning Permission  Granted", "Secretary of State - Intervened", "Secretary of State - Refusal",
             "Secretary of State - Granted", "Planning Permission Expired", "Under Construction", "Operational"]
TECH_SECTOR = {"Solar Photovoltaics": "solar", "Wind Onshore": "onshore_wind", "Wind Offshore": "offshore_wind",
               "Battery": "storage", "Pumped Storage Hydroelectricity": "storage", "Compressed Air Energy Storage": "storage",
               "Liquid Air Energy Storage": "storage", "Flywheels": "storage"}
BNG = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def dmy(s: str) -> date | None:
    s = clean(s)
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def num(s: str) -> float | None:
    try:
        return float(clean(s).replace(",", ""))
    except ValueError:
        return None


def edition_of(entry: dict) -> str:
    """Quarter label from the filename (REPD_Publication_Q3_2026.csv -> 2026-Q3), else fetch date."""
    m = re.search(r"Q([1-4])[_-]?(20\d\d)", entry["path"])
    return f"{m.group(2)}-Q{m.group(1)}" if m else entry["fetched_at"][:10]


def load(path) -> pd.DataFrame:
    raw = (config.ROOT / path).read_bytes()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False, encoding=enc)
        except UnicodeDecodeError:
            continue
    raise ValueError(path)


def record(row: dict, asof: date, edition: str) -> dict | None:
    status = clean(row["Development Status (short)"])
    if status not in LIVE:
        return {"ref": clean(row["Ref ID"]), "status_raw": status, "live": False}
    starts = [dmy(row[c]) for c in STAGE_START[status]]
    starts = [d for d in starts if d]
    stage_start = max(starts) if starts else None
    x, y = num(row["X-coordinate"]), num(row["Y-coordinate"])
    lat = lon = None
    if x and y and 0 < x < 700000 and 0 < y < 1300000:
        lon, lat = BNG.transform(x, y)
        lat, lon = round(lat, 5), round(lon, 5)
    tech = clean(row["Technology Type"])
    jr = clean(row["Judicial Review"])
    dates = {c.replace("  ", " "): (dmy(row[c]).isoformat() if dmy(row[c]) else None) for c in DATE_COLS}
    flags = []
    if not stage_start:
        flags.append("no_stage_start_date")
    if lat is None:
        flags.append("no_coordinates")
    return {
        "ref": clean(row["Ref ID"]),
        "live": True,
        "name": clean(row["Site Name"]),
        "operator": clean(row["Operator (or Applicant)"]) or None,
        "technology": tech,
        "storage_type": clean(row["Storage Type"]) or None,
        "co_located_ref": clean(row["Storage Co-location REPD Ref ID"]) or None,
        "sector": TECH_SECTOR.get(tech, "other_renewables"),
        "capacity_mw": num(row["Installed Capacity (MWelec)"]),
        "status_raw": status,
        "status": STATUS[status],
        "status_detail": clean(row["Development Status"]),
        "stage_start": stage_start.isoformat() if stage_start else None,
        "stage_start_field": next((c.replace("  ", " ") for c in STAGE_START[status] if dmy(row[c]) == stage_start), None),
        "time_in_stage_days": (asof - stage_start).days if stage_start else None,
        "county": clean(row["County"]) or None,
        "region": clean(row["Region"]) or None,
        "country": clean(row["Country"]) or None,
        "planning_authority": clean(row["Planning Authority"]) or None,
        "planning_reference": clean(row["Planning Application Reference"]) or None,
        "appeal_reference": clean(row["Appeal Reference"]) or None,
        "sos_reference": clean(row["Secretary of State Reference"]) or None,
        "sos_intervention": clean(row["Type of Secretary of State Intervention"]) or None,
        "judicial_review": jr or None,
        "lat": lat, "lon": lon,
        "dates": dates,
        "record_last_updated": dmy(row["Record Last Updated (dd/mm/yyyy)"]).isoformat()
            if dmy(row["Record Last Updated (dd/mm/yyyy)"]) else None,
        "asof": asof.isoformat(),
        "edition": edition,
        "flags": flags,
    }


def main() -> int:
    snaps = sorted((e for e in snap.read_manifest(SRC) if e["key"] == "repd.csv" and e["status"] == "new"),
                   key=lambda e: e["fetched_at"])
    if not snaps:
        raise SystemExit("no REPD snapshots; run 01_fetch_repd.py")
    history: dict[str, list[dict]] = {}
    latest: dict[str, dict] = {}
    for e in snaps:
        asof = date.fromisoformat(e["fetched_at"][:10])
        edition = edition_of(e)
        df = load(e["path"])
        for row in df.to_dict("records"):
            rec = record(row, asof, edition)
            if not rec or not rec["ref"]:
                continue
            h = history.setdefault(rec["ref"], [])
            st = {"snapshot_date": asof.isoformat(), "edition": edition, "status": rec["status_raw"],
                  "stage_start": rec.get("stage_start")}
            if not h or (h[-1]["status"], h[-1]["stage_start"]) != (st["status"], st["stage_start"]):
                h.append(st)
            latest[rec["ref"]] = rec
    out = []
    for ref, rec in latest.items():
        if not rec["live"]:
            continue  # only live projects are published; history keeps the rest
        rec["history"] = history[ref]
        out.append(rec)
    out.sort(key=lambda r: (-(r["capacity_mw"] or 0), r["ref"]))
    config.INTERIM.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=0) + "\n")
    big = [r for r in out if (r["capacity_mw"] or 0) >= 50]
    print(f"wrote {len(out)} live REPD projects ({len(big)} >= 50 MW) -> {OUT.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
