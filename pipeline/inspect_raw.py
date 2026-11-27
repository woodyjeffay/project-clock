"""Print row counts and sample rows from the latest raw snapshot of each source.

Usage: python inspect_raw.py [source ...]
"""
from __future__ import annotations

import io
import re
import sys
from collections import Counter

import pandas as pd

import config
import snapshot as snap

pd.set_option("display.width", 200)
pd.set_option("display.max_columns", 30)
pd.set_option("display.max_colwidth", 60)


def latest_path(source: str, key: str):
    e = snap.latest_for_key(source, key)
    return config.ROOT / e["path"] if e else None


def read_csv(path, **kw) -> pd.DataFrame:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return pd.read_csv(io.BytesIO(raw), encoding=enc, dtype=str, keep_default_na=False, **kw)
        except UnicodeDecodeError:
            continue
    raise ValueError(path)


def header(title: str, path) -> None:
    print("\n" + "=" * 100)
    print(f"{title}\n  {path.relative_to(config.ROOT)}")
    print("=" * 100)


def show(df: pd.DataFrame, cols: list[str], n: int = 4, sample: bool = True) -> None:
    sub = df.sample(n, random_state=7) if sample and len(df) > n else df.head(n)
    for _, r in sub.iterrows():
        print("  ---")
        for c in cols:
            v = str(r.get(c, ""))
            print(f"  {c:<42} {v[:110] + ('…' if len(v) > 110 else '')}")


def pins() -> None:
    p = latest_path("pins", "applications.csv")
    df = read_csv(p)
    header(f"PINS NSIP register — {len(df)} rows, {len(df.columns)} cols", p)
    print("Stage:", dict(Counter(df["Stage"]).most_common()))
    show(df, ["Project reference", "Project name", "Stage", "Region", "GPS co-ordinates",
              "Date of application", "Date Examination started", "Date Examination closed",
              "Date of recommendation", "Date of decision"])
    print("  --- edge case: AQUIND")
    show(df[df["Project name"].str.contains("AQUIND", case=False)],
         ["Project reference", "Project name", "Stage", "Date of recommendation", "Date of decision"], sample=False)

    p2 = latest_path("planning_data", "infrastructure-project.csv")
    d2 = read_csv(p2)
    header(f"planning.data.gov.uk infrastructure-project — {len(d2)} rows", p2)
    print("has geometry:", (d2["geometry"] != "").sum(), " has point:", (d2["point"] != "").sum())
    show(d2, ["reference", "name", "infrastructure-project-type", "decision-date",
              "infrastructure-project-decision", "point"], n=3)


def repd() -> None:
    p = latest_path("repd", "repd.csv")
    df = read_csv(p)
    header(f"REPD — {len(df)} rows, {len(df.columns)} cols", p)
    status_col = next(c for c in df.columns if c.startswith("Development Status (short)"))
    print("Status (top 10):", dict(Counter(df[status_col]).most_common(10)))
    cap = pd.to_numeric(df["Installed Capacity (MWelec)"].str.replace(",", ""), errors="coerce")
    print(f">=50MW: {(cap >= 50).sum()} rows")
    print("Columns with double spaces:", [c for c in df.columns if "  " in c])
    show(df[cap >= 50], ["Ref ID", "Site Name", "Technology Type", "Installed Capacity (MWelec)",
                         status_col, "Country", "Planning Authority", "Planning Application Submitted",
                         "Planning Permission  Granted", "Under Construction", "Operational"])


def tec() -> None:
    p = latest_path("tec", "tec_register.csv")
    df = read_csv(p)
    header(f"NESO TEC register — {len(df)} rows, {len(df.columns)} cols", p)
    print("Project Status:", dict(Counter(df["Project Status"]).most_common()))
    print("Gate:", dict(Counter(df["Gate"]).most_common()))
    show(df, ["Project ID", "Project Name", "Customer Name", "Connection Site", "Plant Type",
              "Cumulative Total Capacity (MW)", "MW Effective From", "Project Status", "Gate"])


def gmpp() -> None:
    entries = [e for e in snap.read_manifest("gmpp") if e["status"] == "new" and not e["key"].startswith("_meta")]
    by_year: dict[str, Counter] = {}
    for e in entries:
        slug = e["key"].split("/")[0]
        m = re.search(r"(20\d\d)(?:-(?:20)?(\d\d))?", slug)
        yr = {"nista-major-projects-annual-report-2025-26": "2026", "nista-annual-report-2024-2025": "2025"}.get(slug, m.group(1) if m else "?")
        ext = e["key"].rsplit(".", 1)[-1].lower()
        by_year.setdefault(yr, Counter())[ext] += 1
    print("\n" + "=" * 100)
    print(f"GMPP archive — {len(entries)} data files")
    print("=" * 100)
    for yr in sorted(by_year):
        print(f"  {yr}: {dict(by_year[yr])}")

    cur_url, prev_url = config.SOURCES["gmpp"]["known_files"]
    paths = {e["url"]: config.ROOT / e["path"] for e in entries}
    cur, prev = read_csv(paths[cur_url]), read_csv(paths[prev_url])
    for label, url, df in (("2025-26", cur_url, cur), ("2024-25", prev_url, prev)):
        header(f"GMPP {label} — {len(df)} rows, {len(df.columns)} cols", paths[url])
        print("Columns:", list(df.columns))
        cat = next((c for c in df.columns if "Category" in c), None)
        if cat:
            print("Category:", dict(Counter(df[cat]).most_common()))

    def col(df, *needles):
        return next(c for c in df.columns if all(n.lower() in c.lower() for n in needles))

    cid, pid = "Major Projects ID", "GMPP ID"
    ced, ped = col(cur, "End Date"), col(prev, "End Date")
    c2 = cur[cur[cid] != ""].drop_duplicates(cid)
    p2 = prev[prev[pid] != ""].drop_duplicates(pid)
    both = c2.merge(p2, left_on=cid, right_on=pid, suffixes=("_cur", "_prev"))
    changed = both[both[ced + "_cur"] != both[ped + "_prev"]]
    print(f"blank IDs: 2025-26={(cur[cid] == '').sum()}, 2024-25={(prev[pid] == '').sum()}")
    print(f"\nID overlap 2025-26 ∩ 2024-25: {len(both)}; end date changed: {len(changed)}")
    infra = cur[cur[col(cur, "Category")].str.contains("Infrastructure", case=False)]
    show(infra, [cid, col(cur, "Project Name"), col(cur, "Department"), "IPA Delivery Confidence Assessment",
                 col(cur, "Start Date"), ced, col(cur, "Schedule Narrative"), col(cur, "Whole Life Cost")], n=3)
    print("  --- odd End Date values (non dd/mm/yyyy):")
    odd = cur[~cur[ced].str.fullmatch(r"\d{2}/\d{2}/\d{4}")][ced]
    for v, n in Counter(o[:90] for o in odd).most_common(8):
        print(f"   {n:>3} × {v!r}")


ALL = {"pins": pins, "repd": repd, "tec": tec, "gmpp": gmpp}

if __name__ == "__main__":
    for name in sys.argv[1:] or ALL:
        ALL[name]()
