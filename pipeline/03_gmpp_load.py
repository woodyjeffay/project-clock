"""Load every archived GMPP edition (2013–2026) into one long table.

Two layouts exist:
  2013–2020 publications: transposed (each row is a field, each column a project)
  2021+     publications: one row per project
Field labels drift between years, so columns are mapped by keyword rules (FIELD_RULES).

Output: data/interim/gmpp_rows.csv — one row per (edition, project), canonical fields
        plus the raw end-date string and its parsed form (see gmpp_dates.py).
"""
from __future__ import annotations

import csv
import io
import re
import sys
from collections import Counter
from datetime import date

import config
import snapshot as snap
from gmpp_dates import detect_mdy, parse_end_date

SRC = "gmpp"
OUT = config.INTERIM / "gmpp_rows.csv"

# (canonical field, predicate on lower-cased, whitespace-collapsed label). First match wins.
FIELD_RULES: list[tuple[str, callable]] = [
    ("source_id", lambda l: l in {"gmpp id number", "gmpp id", "major projects id", "id numbers"}),
    ("name", lambda l: l.startswith("project name")),
    ("department", lambda l: l == "department"),
    ("category", lambda l: l.startswith("annual report category")),
    ("description", lambda l: l.startswith(("description", "detailed description", "project description"))),
    ("dca_commentary", lambda l: ("commentary" in l and ("rag" in l or "delivery confidence" in l))
                                 or l.startswith("departmental narrative, actions on delivery confidence")),
    ("dca_sro", lambda l: l.startswith("sro delivery confidence")),
    ("dca", lambda l: l.startswith(("ipa delivery confidence", "mpa rag rating", "ipa rag rating",
                                    "ipa/sro delivery confidence"))),
    ("start_date", lambda l: "start date" in l),
    ("end_date", lambda l: "end date" in l),
    ("schedule_narrative", lambda l: "narrative on schedule" in l or l == "schedule narrative"),
    ("cost_narrative", lambda l: "narrative on budgeted whole life" in l or l == "costs narrative"),
    ("wlc_m", lambda l: ("whole life cost" in l and "narrative" not in l)
                        or l.startswith("total budgeted whole life costs")),
]
FIELDS = ["edition", "asof", "publication", "file", "layout", "date_order", "source_id", "name", "department",
          "category", "description", "dca", "dca_sro", "dca_commentary", "start_date", "end_date",
          "schedule_narrative", "wlc_m", "cost_narrative"]


def norm_label(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("œ", "£")).strip().lower()


def map_label(label: str) -> str | None:
    l = norm_label(label)
    if not l:
        return None
    for field, pred in FIELD_RULES:
        if pred(l):
            return field
    return None


def decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("undecodable")


MONTH = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}


def edition_asof(publication: str, filename: str) -> date:
    """Data 'as at' date for an edition. Prefer what the filename says; fall back to the
    publication-year convention (Sept of year-1 up to 2020; 31 March from 2021)."""
    if publication == "nista-major-projects-annual-report-2025-26":
        return date(2026, 3, 31)
    if publication == "nista-annual-report-2024-2025":
        return date(2025, 3, 31)
    f = filename.lower()
    if m := re.search(r"q2-(20\d\d)-\d\d", f):
        return date(int(m.group(1)), 9, 30)
    if m := re.search(r"(january|february|march|april|may|june|july|august|september|october|november|december)[_\s-]*(20\d\d)", f):
        mo, y = MONTH[m.group(1)], int(m.group(2))
        return date(y, mo, 30 if mo in (4, 6, 9, 11) else 31 if mo != 2 else 28)
    years = [int(y) for y in re.findall(r"20\d\d", publication)]
    y = years[-1] if years else 2014  # "...-for-defra" (2014 edition) has no year in its slug
    return date(y - 1, 9, 30) if y <= 2020 else date(y, 3, 31)


def records_from_csv(text: str) -> tuple[str, list[dict[str, str]], list[str]]:
    rows = list(csv.reader(io.StringIO(text, newline="")))
    rows = [r for r in rows if any(c.strip() for c in r)]
    # Row-per-project layout: some header row maps 'name' plus at least 4 other fields.
    for hi, r in enumerate(rows[:5]):
        mapped = [map_label(c) for c in r]
        if "name" in mapped and len({m for m in mapped if m}) >= 5:
            unmapped = [c for c, m in zip(r, mapped) if not m and c.strip()]
            out = []
            for row in rows[hi + 1:]:
                rec: dict[str, str] = {}
                for c, m in zip(row, mapped):
                    if m and m not in rec:
                        rec[m] = c.strip()
                if rec.get("name"):
                    out.append(rec)
            return "rows", out, unmapped
    # Transposed layout: first column holds labels.
    label_rows = [(map_label(r[0]), r) for r in rows if r]
    if not any(m == "name" for m, _ in label_rows):
        raise ValueError("no 'Project name' label found")
    name_row = next(r for m, r in label_rows if m == "name")
    ncols = len(name_row)
    out = [dict() for _ in range(ncols)]
    unmapped = []
    for m, r in label_rows:
        if not m:
            if r[0].strip():
                unmapped.append(r[0].strip()[:80])
            continue
        for j in range(1, min(len(r), ncols)):
            if m not in out[j]:
                out[j][m] = r[j].strip()
    return "transposed", [o for o in out[1:] if o.get("name")], unmapped


def main() -> int:
    entries = [e for e in snap.read_manifest(SRC)
               if e["status"] == "new" and not e["key"].startswith("_meta") and e["key"].lower().endswith(".csv")]
    all_rows: list[dict] = []
    unmapped_labels: Counter = Counter()
    for e in sorted(entries, key=lambda e: e["key"]):
        pub, fname = e["key"].split("/", 1)
        text = decode((config.ROOT / e["path"]).read_bytes())
        try:
            layout, recs, unmapped = records_from_csv(text)
        except ValueError as ex:
            print(f"  ! {e['key']}: {ex}", file=sys.stderr)
            continue
        unmapped_labels.update(norm_label(u)[:70] for u in unmapped)
        asof = edition_asof(pub, fname)
        mdy = detect_mdy([r.get("end_date", "") for r in recs] + [r.get("start_date", "") for r in recs])
        for rec in recs:
            row = {"edition": asof.isoformat(), "asof": asof.isoformat(), "publication": pub,
                   "file": e["path"], "layout": layout, "date_order": "mdy" if mdy else "dmy", **rec}
            row.update({f"end_{k}": v for k, v in parse_end_date(rec.get("end_date", ""), mdy).items()})
            all_rows.append(row)

    # The same edition is sometimes republished under two GOV.UK pages (e.g. DEFRA's
    # September 2014 data appears on both its 2014 and 2015 pages). Keep one copy.
    seen: dict[tuple, dict] = {}
    deduped = []
    for r in all_rows:
        k = (r["edition"], r.get("department", "").upper(), r.get("name", "").strip().lower(), r.get("end_date", ""))
        if k in seen:
            seen[k]["also_in"] = (seen[k].get("also_in", "") + " " + r["publication"]).strip()
            continue
        seen[k] = r
        deduped.append(r)
    if dropped := len(all_rows) - len(deduped):
        print(f"dropped {dropped} rows duplicated across publications of the same edition")
    all_rows = deduped

    config.INTERIM.mkdir(parents=True, exist_ok=True)
    fields = FIELDS + sorted({k for r in all_rows for k in r} - set(FIELDS))
    with OUT.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(all_rows)

    by_ed = Counter(r["edition"] for r in all_rows)
    print(f"wrote {len(all_rows)} rows from {len(entries)} files -> {OUT.relative_to(config.ROOT)}")
    for ed in sorted(by_ed):
        n_pubs = len({r['publication'] for r in all_rows if r['edition'] == ed})
        print(f"  {ed}: {by_ed[ed]:4} projects from {n_pubs:2} files")
    noise = [(l, n) for l, n in unmapped_labels.most_common() if n > 1][:15]
    if noise:
        print("unmapped labels (count>1):", noise)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
