"""Backfill older editions of the NESO TEC register from the Wayback Machine.

Only the latest TEC edition is online, so slip (how far a stage's "MW Effective From"
moved) needs older editions. The Internet Archive has captured some of them.

Discovery: Wayback CDX prefix queries over every URL family the register has lived at
  - api.neso.energy/dataset/<pkg>/resource/<res>/download/<file>.csv       (NESO, 2024-)
    These are 302s to a signed Cloudflare R2 URL; Wayback replays the redirect.
  - <r2 bucket>/dx-national-grid/national-grid/resources/<res>/<file>.csv  (redirect target)
  - data.nationalgrideso.com/backend/dataset/<pkg>/resource/<res>/download/<file>.csv  (ESO, -2024)
  - api.nationalgrideso.com/dataset/<pkg>/resource/<res>/download/<file>.csv  (302 -> GCS)
  - storage.googleapis.com/dx-national-grid/national-grid/resources/<res>/<file>.csv
NB the CKAN download URL redirects to whatever edition was current *at capture time*,
so a capture of .../download/tec-register-17-09-2021.csv taken in 2023 is really the
June 2023 edition. The edition filename is therefore taken from the final URL.
Downloads use the raw-content form https://web.archive.org/web/<ts>id_/<original>.

Each capture is validated (CSV header must look like the TEC register; HTML error
pages are rejected) and archived via snapshot.save under the normal "tec_register.csv"
key, so 05b_normalise_tec.py replays it alongside live fetches. Dedupe is against
*every* archived copy (dedupe="any"): byte-identical editions are never written twice.

Resumable: captures already archived (meta wayback_original + wayback_timestamp) or
already judged (data/interim/tec_wayback_seen.json: rejected / duplicate) are skipped.

  python 06_backfill_tec_wayback.py [--max-captures 60] [--dry-run]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import time
from pathlib import PurePosixPath
from urllib.parse import unquote, urlparse

import requests

import config
import snapshot as snap

SRC = "tec"
KEY = "tec_register.csv"
PKG = "cbd45e54-e6e2-4a38-99f1-8de6fd96d7c1"
RES = config.SOURCES[SRC]["resource_id"]
CDX = "https://web.archive.org/cdx/search/cdx"
DELAY_S = 1.5
SEEN = config.INTERIM / "tec_wayback_seen.json"

PREFIXES = [
    f"api.neso.energy/dataset/{PKG}/resource/{RES}/download/",
    f"83025b28472d6aa2bf5ae59f3724aa78.eu.r2.cloudflarestorage.com/dx-national-grid/national-grid/resources/{RES}/",
    f"data.nationalgrideso.com/backend/dataset/{PKG}/resource/{RES}/download/",
    f"api.nationalgrideso.com/dataset/{PKG}/resource/{RES}/download/",
    # ESO-era redirect target (2023-2024), same bucket layout as the R2 one.
    f"storage.googleapis.com/dx-national-grid/national-grid/resources/{RES}/",
]
# Mimetypes Wayback records for the CSV itself (302 = redirect we let Wayback replay).
CSVISH = {"text/csv", "application/csv", "application/octet-stream", "binary/octet-stream",
          "text/plain", "application/vnd.ms-excel", "unk", "application/x-csv", "text/x-csv"}

_last_req = 0.0


def polite_get(url: str, *, params: dict | None = None, tries: int = 6) -> requests.Response:
    """GET with >= DELAY_S between requests and exponential backoff on 429/5xx/network errors."""
    global _last_req
    err: object = None
    for attempt in range(tries):
        wait = DELAY_S - (time.monotonic() - _last_req)
        if wait > 0:
            time.sleep(wait)
        _last_req = time.monotonic()
        try:
            r = snap.session().get(url, params=params, timeout=config.REQUEST_TIMEOUT)
            if r.status_code == 429 or r.status_code >= 500:
                err = f"HTTP {r.status_code}"
            else:
                return r
        except requests.RequestException as e:
            err = e
        backoff = min(120, 5 * 2 ** attempt)
        print(f"    retry in {backoff}s ({err})", file=sys.stderr)
        time.sleep(backoff)
    raise RuntimeError(f"GET failed after {tries} attempts: {url}: {err}")


def filename_of(original: str) -> str:
    return unquote(PurePosixPath(urlparse(original).path).name)


def discover() -> list[dict]:
    caps: dict[str, dict] = {}
    failed = []
    for prefix in PREFIXES:
        try:
            # "<prefix>*" is the same as matchType=prefix but far less prone to 503s.
            r = polite_get(CDX, params={"url": prefix + "*", "output": "json",
                                         "fl": "timestamp,original,mimetype,statuscode,digest,length",
                                         "collapse": "digest", "limit": "10000"})
            rows = r.json() if r.status_code == 200 and r.text.strip() else []
        except (RuntimeError, ValueError) as e:
            print(f"  CDX {prefix[:70]}...: FAILED ({e}); will retry next run")
            failed.append(prefix)
            continue
        hdr, body = (rows[0], rows[1:]) if rows else ([], [])
        kept = 0
        for row in body:
            c = dict(zip(hdr, row))
            fn = filename_of(c["original"])
            if not fn.lower().endswith(".csv"):
                continue
            ok = (c["statuscode"] == "200" and c["mimetype"] in CSVISH) or c["statuscode"] in ("301", "302")
            if not ok:
                continue
            c["filename"] = fn
            # Same bytes captured under several URLs/timestamps: keep the earliest, but a 302's
            # digest is the redirect page, so key redirects by URL+timestamp instead.
            k = c["digest"] if c["statuscode"] == "200" else f"{c['original']}@{c['timestamp']}"
            if k not in caps or c["timestamp"] < caps[k]["timestamp"]:
                caps[k] = c
            kept += 1
        print(f"  CDX {prefix[:70]}...: {len(body)} rows, {kept} candidate(s)")
    # One download per (filename, digest); prefer real 200 captures over redirects.
    out = sorted(caps.values(), key=lambda c: (c["statuscode"] != "200", c["timestamp"]))
    if failed and len(failed) == len(PREFIXES):
        raise SystemExit("every CDX query failed (Wayback unavailable?)")
    return out


def sniff(body: bytes) -> tuple[str, list[str], int]:
    """(verdict, header, rows). verdict: ok | no_project_id | not_tec | html | empty."""
    if not body.strip():
        return "empty", [], 0
    head = body[:2048].lstrip().lower()
    if head.startswith((b"<!doctype", b"<html", b"<?xml", b"{")) or b"<html" in head[:512]:
        return "html", [], 0
    text = body.decode("utf-8-sig", "replace")
    rows = list(csv.reader(io.StringIO(text)))
    header = [h.strip() for h in rows[0]] if rows else []
    hl = {h.lower() for h in header}
    if not any("effective from" in h for h in hl) or not any("project" in h for h in hl):
        return "not_tec", header, len(rows) - 1
    if "project id" not in hl:
        return "no_project_id", header, len(rows) - 1
    return "ok", header, len(rows) - 1


def edition_label(fn: str, ts: str) -> str:
    m = re.search(r"(\d{1,2})-([a-z]+|\d{1,2})-(20\d\d)", fn, re.I)
    return f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}" if not m else m.group(0).lower()


def load_seen() -> dict:
    try:
        return json.loads(SEEN.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-captures", type=int, default=60, help="max downloads this run")
    ap.add_argument("--dry-run", action="store_true", help="discover only")
    a = ap.parse_args()

    done = {(e.get("meta") or {}).get("wayback_original", e.get("url")) + "@" + (e.get("meta") or {})["wayback_timestamp"]
            for e in snap.read_manifest(SRC) if e["key"] == KEY and (e.get("meta") or {}).get("wayback_timestamp")}
    known_sha = {e["sha256"] for e in snap.read_manifest(SRC) if e["key"] == KEY and e["status"] == "new"}
    seen = load_seen()

    print("discovering captures")
    caps = discover()
    todo = [c for c in caps if f"{c['original']}@{c['timestamp']}" not in done
            and f"{c['original']}@{c['timestamp']}" not in seen]
    print(f"found {len(caps)} distinct capture(s); {len(caps) - len(todo)} already handled; "
          f"{len(todo)} to fetch (cap {a.max_captures})")
    if a.dry_run:
        for c in todo:
            print(f"  {c['timestamp']} {c['statuscode']} {c['mimetype']:<24} {c['filename']}")
        return 0

    counts = {"new": 0, "unchanged": 0, "duplicate": 0, "rejected": 0, "error": 0}
    headers: dict[str, list[str]] = {}
    for c in todo[: a.max_captures]:
        tag = f"{c['original']}@{c['timestamp']}"
        wb = f"https://web.archive.org/web/{c['timestamp']}id_/{c['original']}"
        try:
            r = polite_get(wb)
        except RuntimeError as e:
            counts["error"] += 1
            print(f"  [    error] {c['filename']} {c['timestamp']}: {e}")
            continue  # not recorded as seen: retried next run
        body = r.content if r.status_code == 200 else b""
        verdict, header, nrows = sniff(body) if body else (f"http_{r.status_code}", [], 0)
        # The edition is whatever the redirect chain ended on (see module docstring).
        final = re.sub(r"^https?://web\.archive\.org/web/\d+(id_)?/", "", r.url)
        fn = filename_of(final) or c["filename"]
        if verdict not in ("ok", "no_project_id"):
            counts["rejected"] += 1
            seen[tag] = {"verdict": verdict, "filename": fn, "final_url": r.url}
            print(f"  [ rejected] {fn} {c['timestamp']}: {verdict}")
            continue
        headers.setdefault("|".join(header), []).append(fn)
        sha = hashlib.sha256(body).hexdigest()
        if sha in known_sha:
            counts["duplicate"] += 1
            seen[tag] = {"verdict": "duplicate", "filename": fn, "sha256": sha}
            print(f"  [duplicate] {fn} {c['timestamp']} (bytes already archived)")
            continue
        res = snap.save(SRC, KEY, f"wayback/{edition_label(fn, c['timestamp'])}-{fn}", body,
                        url=c["original"], dedupe="any",
                        meta={"edition_file": fn, "wayback_timestamp": c["timestamp"],
                              "wayback_original": c["original"], "source": "wayback",
                              "requested_file": c["filename"], "final_url": final.split("?")[0],
                              "rows": nrows, "has_project_id": verdict == "ok"})
        known_sha.add(sha)
        counts[res.status] = counts.get(res.status, 0) + 1
        snap.report(f"{fn} @{c['timestamp']} ({nrows} rows{'' if verdict == 'ok' else ', NO Project ID'})", res)

    config.INTERIM.mkdir(parents=True, exist_ok=True)
    SEEN.write_text(json.dumps(seen, indent=1, sort_keys=True) + "\n")
    print("summary:", json.dumps(counts))
    if len(headers) > 1:
        print("header variants seen this run:")
        for h, fns in headers.items():
            print(f"  {len(fns)} file(s) e.g. {fns[0]}: {h[:300]}")
    left = max(0, len(todo) - a.max_captures)
    if left:
        print(f"{left} capture(s) left; run again to continue")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
