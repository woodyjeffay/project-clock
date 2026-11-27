"""Normalise the NESO Transmission Entry Capacity (TEC) register across snapshots.

The register lists contracted grid connections in Great Britain. A project can have
several rows (stages), each adding MW from its own "MW Effective From" date.

Inputs : every archived TEC snapshot (key tec_register.csv), oldest first. Wayback
         backfills (step 6) are archived under the same key, so they slot into history.
Output : data/interim/tec_projects.json

Delay (baseline_type = "earlier_published_forecast"):
  per stage, baseline = the earliest MW Effective From seen in any snapshot,
  forecast = the date in the latest snapshot; slip_days = forecast - baseline.
  The project's slip is the slip of its first (earliest) unbuilt stage.
  With a single snapshot, every slip is 0 (no history yet).

Stage restructuring: stages are keyed by (Project ID, Stage), and NESO sometimes
re-cuts a project's stages (e.g. 2 stages of 400+200 MW become one 600 MW row). The
slip is still reported, but each stage carries `slip_basis`:
  "same_tranche"       cumulative MW and the project's stage count are the same in the
                       baseline edition and the latest one (like-for-like comparison);
  "stage_restructured" they differ, so the baseline may refer to a different tranche.
Project IDs: 2023 editions use 15-character Salesforce IDs, later ones the 18-character
form; sf18() converts so the same project matches across the change.
"""
from __future__ import annotations

import io
import json
import re
from datetime import date

import pandas as pd

import config
import snapshot as snap

SRC = "tec"
OUT = config.INTERIM / "tec_projects.json"


def dmy(s: str) -> date | None:
    """Parse "MW Effective From". Current editions use D/M/YYYY; Wayback editions from
    2023-2025 (and 11 Sep 2026) use YYYY/MM/DD or YYYY-MM-DD."""
    s = (s or "").strip()
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T]00:00(?::00)?)?", s)
        if not m:
            return None
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def sf18(pid: str) -> str:
    """15-char case-sensitive Salesforce ID -> 18-char form (checksum suffix)."""
    if len(pid) != 15 or not pid.isalnum():
        return pid
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"
    return pid + "".join(alphabet[sum(1 << j for j, c in enumerate(pid[k:k + 5]) if c.isupper())]
                         for k in (0, 5, 10))


def num(s) -> float | None:
    try:
        return float(str(s).replace(",", "").strip())
    except ValueError:
        return None


MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]


def edition_date(entry: dict) -> date:
    """Edition date from the published filename, else Wayback capture date, else fetch date.

    Filenames seen: tec-register-23-november-2026.csv, tec-register-27-09-2024.csv.
    """
    meta = entry.get("meta") or {}
    name = meta.get("edition_file") or entry["path"]
    m = re.search(r"(\d{1,2})-(" + "|".join(MONTHS) + r")-(20\d\d)", name, re.I)
    if m:
        return date(int(m.group(3)), MONTHS.index(m.group(2).lower()) + 1, int(m.group(1)))
    m = re.search(r"(?<!\d)(\d{1,2})-(\d{1,2})-(20\d\d)(?!\d)", name)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass
    ts = meta.get("wayback_timestamp")
    if ts:
        return date(int(ts[:4]), int(ts[4:6]), int(ts[6:8]))
    return date.fromisoformat(entry["fetched_at"][:10])


# Canonical column -> alternative spellings seen in older editions (matched
# case-insensitively, ignoring whitespace). Current editions use the canonical names.
COLUMN_ALIASES: dict[str, list[str]] = {
    "Project ID": [],
    "Stage": [],
    "MW Effective From": [],
    "Project Number": ["Project No"],   # Dec 2023 edition
    "Project Name": [],
    "Customer Name": [],
    "Connection Site": [],
    "Plant Type": [],
    "HOST TO": [],
    "Agreement Type": [],
    "Project Status": [],
    "Gate": [],
    "MW Connected": [],
    "MW Increase / Decrease": [],
    "Cumulative Total Capacity (MW)": [],
}


def _norm(h: str) -> str:
    return re.sub(r"\s+", " ", h.replace("\ufeff", "")).strip().lower()


def canonicalise(df: pd.DataFrame) -> pd.DataFrame:
    """Rename alias columns to canonical names; add any missing canonical column as ""."""
    lookup = {_norm(c): c for c in df.columns}
    ren = {}
    for canon, alts in COLUMN_ALIASES.items():
        for cand in [canon, *alts]:
            if _norm(cand) in lookup:
                ren[lookup[_norm(cand)]] = canon
                break
    df = df.rename(columns=ren)
    for canon in COLUMN_ALIASES:
        if canon not in df.columns:
            df[canon] = ""
    return df


def main() -> int:
    snaps = [e for e in snap.read_manifest(SRC) if e["key"] == "tec_register.csv" and e["status"] == "new"]
    snaps.sort(key=edition_date)
    if not snaps:
        raise SystemExit("no TEC snapshots; run 01_fetch_tec.py")

    projects: dict[str, dict] = {}
    stage_hist: dict[tuple[str, str], list[tuple[str, str | None]]] = {}
    stage_cum: dict[tuple[str, str], dict[str, float | None]] = {}   # (pid, stage) -> {edition: cum MW}
    n_stages: dict[str, dict[str, int]] = {}                          # pid -> {edition: rows}
    latest_ed = edition_date(snaps[-1])
    seen_latest: set[str] = set()
    skipped: list[str] = []
    for e in snaps:
        ed = edition_date(e)
        raw = pd.read_csv(io.BytesIO((config.ROOT / e["path"]).read_bytes()), dtype=str,
                          keep_default_na=False, encoding="utf-8-sig")
        if not any(_norm(c) in {_norm(a) for a in ["Project ID", *COLUMN_ALIASES["Project ID"]]} for c in raw.columns):
            # Without a stable Project ID rows cannot be matched across editions (names and
            # stage numbers are not unique), so the edition cannot contribute to slip.
            skipped.append(f"{ed} {e['path']} (no Project ID column)")
            continue
        df = canonicalise(raw)
        for r in df.to_dict("records"):
            pid = sf18(r["Project ID"].strip())
            if not pid:
                continue
            stage = r["Stage"].strip() or "1"
            eff = dmy(r["MW Effective From"])
            stage_cum.setdefault((pid, stage), {})[ed.isoformat()] = num(r["Cumulative Total Capacity (MW)"])
            n_stages.setdefault(pid, {})
            n_stages[pid][ed.isoformat()] = n_stages[pid].get(ed.isoformat(), 0) + 1
            h = stage_hist.setdefault((pid, stage), [])
            if not h or h[-1][1] != (eff.isoformat() if eff else None):
                h.append((ed.isoformat(), eff.isoformat() if eff else None))
            p = projects.setdefault(pid, {"stages": {}})
            p.update({
                "project_id": pid,
                "project_number": r["Project Number"].strip() or None,
                "name": r["Project Name"].strip(),
                "customer": r["Customer Name"].strip() or None,
                "connection_site": r["Connection Site"].strip() or None,
                "plant_type": r["Plant Type"].strip() or None,
                "host_to": r["HOST TO"].strip() or None,
                "agreement_type": r["Agreement Type"].strip() or None,
                "status": r["Project Status"].strip() or None,
                "gate": r["Gate"].strip() or None,
                "last_edition": ed.isoformat(),
            })
            p["stages"][stage] = {
                "stage": stage,
                "mw_connected": num(r["MW Connected"]),
                "mw_change": num(r["MW Increase / Decrease"]),
                "mw_cumulative": num(r["Cumulative Total Capacity (MW)"]),
                "effective_from": eff.isoformat() if eff else None,
                "row_status": r["Project Status"].strip() or None,
            }
            if ed == latest_ed:
                seen_latest.add(pid)

    out = []
    for pid, p in projects.items():
        stages = []
        for st in sorted(p["stages"].values(), key=lambda s: (s["effective_from"] or "9999", s["stage"])):
            hist = stage_hist[(pid, st["stage"])]
            dated = [d for _, d in hist if d]
            baseline = min(dated) if dated else None
            slip = ((date.fromisoformat(st["effective_from"]) - date.fromisoformat(baseline)).days
                    if baseline and st["effective_from"] else None)
            base_ed = next((a for a, d in hist if d == baseline), None)
            last_ed = max(stage_cum[(pid, st["stage"])])
            basis = None
            if slip:
                same = (stage_cum[(pid, st["stage"])].get(base_ed) == stage_cum[(pid, st["stage"])][last_ed]
                        and n_stages[pid].get(base_ed) == n_stages[pid].get(last_ed))
                basis = "same_tranche" if same else "stage_restructured"
            stages.append({**st, "baseline_effective_from": baseline, "baseline_edition": base_ed,
                           "slip_days": slip, "slip_basis": basis,
                           "history": [{"edition": a, "effective_from": b} for a, b in hist]})
        unbuilt = [s for s in stages if s["row_status"] != "Built" and s["effective_from"]]
        first = unbuilt[0] if unbuilt else None
        caps = [s["mw_cumulative"] for s in stages if s["mw_cumulative"] is not None]
        out.append({
            **{k: v for k, v in p.items() if k != "stages"},
            # Project status = status of the first unbuilt stage (rows are per stage).
            "status": (first or (stages[-1] if stages else {})).get("row_status") or p.get("status"),
            "capacity_mw": max(caps) if caps else None,
            "first_unbuilt_connection_date": first["effective_from"] if first else None,
            "first_unbuilt_baseline": first["baseline_effective_from"] if first else None,
            "slip_days": first["slip_days"] if first else None,
            "slip_basis": first["slip_basis"] if first else None,
            "editions_seen": len(n_stages.get(pid, {})),   # editions the project appears in
            "first_edition": min(n_stages[pid]) if n_stages.get(pid) else None,
            "in_latest": pid in seen_latest,
            "latest_edition": latest_ed.isoformat(),
            "stages": stages,
        })
    out.sort(key=lambda p: -(p["capacity_mw"] or 0))
    config.INTERIM.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=0) + "\n")
    for sk in skipped:
        print(f"  skipped edition {sk}")
    used = len(snaps) - len(skipped)
    print(f"wrote {len(out)} TEC projects from {used} snapshot(s) "
          f"({snaps and edition_date(snaps[0])} .. {latest_ed}) -> {OUT.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
