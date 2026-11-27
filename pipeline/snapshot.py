"""Append-only raw snapshot archive.

Layout:   data/raw/<source>/<YYYY-MM-DD>/<relative filename>
Manifest: data/raw/<source>/manifest.jsonl  (one line per fetch attempt, append-only)

Rules
- A file on disk is never overwritten or deleted (exclusive create).
- Each logical file has a stable `key`. If a fetched body is byte-identical to the
  latest archived version of that key, nothing new is written; the manifest
  records an "unchanged" sighting so we still know the source was checked that day.
- If the same key changes twice in one day, the second copy gets a __HHMMSS suffix.
- For content-addressed URLs (GOV.UK /media/<id>/ assets never change), callers can
  use `seen_url()` to skip re-downloading entirely.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import time
from typing import Callable
from dataclasses import dataclass
from pathlib import Path

import requests

import config

_session: requests.Session | None = None


def session() -> requests.Session:
    global _session
    if _session is None:
        s = requests.Session()
        s.headers["User-Agent"] = config.USER_AGENT
        _session = s
    return _session


def get(url: str, *, params: dict | None = None, retries: int = 4) -> requests.Response:
    last: Exception | None = None
    for attempt in range(retries):
        try:
            r = session().get(url, params=params, timeout=config.REQUEST_TIMEOUT)
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"{r.status_code} for {url}", response=r)
            r.raise_for_status()
            return r
        except requests.RequestException as e:  # noqa: PERF203
            last = e
            time.sleep(2 ** attempt)
    raise RuntimeError(f"GET failed after {retries} attempts: {url}: {last}")


def get_json(url: str, **kw) -> dict:
    return get(url, **kw).json()


@dataclass
class SaveResult:
    status: str  # "new" | "unchanged" | "skipped_seen_url"
    path: Path | None
    sha256: str | None
    bytes: int


def _source_dir(source: str) -> Path:
    d = config.RAW / source
    d.mkdir(parents=True, exist_ok=True)
    return d


def _manifest(source: str) -> Path:
    return _source_dir(source) / "manifest.jsonl"


def read_manifest(source: str) -> list[dict]:
    p = _manifest(source)
    if not p.exists():
        return []
    with p.open() as f:
        return [json.loads(line) for line in f if line.strip()]


def _append_manifest(source: str, entry: dict) -> None:
    with _manifest(source).open("a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def latest_for_key(source: str, key: str) -> dict | None:
    """Most recent manifest entry that actually wrote a file for this key.

    Backfilled historical copies (meta source "wayback") are archived after the live
    copy but are older editions, so they only count when nothing live exists.
    """
    hits = [e for e in read_manifest(source) if e["key"] == key and e["status"] == "new"]
    live = [e for e in hits if (e.get("meta") or {}).get("source") != "wayback"]
    return (live or hits)[-1] if hits else None


def seen_url(source: str, url: str) -> bool:
    return any(e.get("url") == url and e["status"] == "new" for e in read_manifest(source))


_SCRIPT_STYLE = re.compile(rb"<(script|style)\b.*?</\1>", re.S | re.I)
_TAG = re.compile(rb"<[^>]+>")
_WS = re.compile(rb"\s+")


def html_text_fingerprint(body: bytes) -> bytes:
    """Visible text only, so per-request nonces/tokens don't count as a change."""
    t = _TAG.sub(b" ", _SCRIPT_STYLE.sub(b" ", body))
    return _WS.sub(b" ", html.unescape(t.decode("utf-8", "replace")).encode()).strip()


def csv_fingerprint_ignoring(*columns: str) -> Callable[[bytes], bytes]:
    """Fingerprint a CSV with some volatile columns (e.g. a regenerated entry-date) blanked."""
    import csv as _csv
    import io as _io

    _csv.field_size_limit(1 << 30)  # geometry cells can be several MB

    def fp(body: bytes) -> bytes:
        rows = _csv.reader(_io.StringIO(body.decode("utf-8-sig", "replace")))
        header = next(rows, [])
        drop = {i for i, h in enumerate(header) if h in columns}
        out = _io.StringIO()
        w = _csv.writer(out)
        w.writerow(header)
        for row in rows:
            w.writerow(["" if i in drop else v for i, v in enumerate(row)])
        return out.getvalue().encode()
    return fp


def save(
    source: str,
    key: str,
    filename: str,
    body: bytes,
    *,
    url: str | None = None,
    meta: dict | None = None,
    fingerprint: Callable[[bytes], bytes] | None = None,
    dedupe: str = "latest",
) -> SaveResult:
    """Archive `body` under data/raw/<source>/<today>/<filename> unless unchanged.

    `fingerprint` (optional) maps the body to the bytes used for change detection,
    e.g. visible text of an HTML page. The raw body is always what gets stored.
    `dedupe`: "latest" (default) compares against the latest archived copy of `key`;
    "any" compares against every archived copy, for keys whose history is backfilled
    out of order (e.g. TEC editions recovered from the Wayback Machine).
    """
    sha = hashlib.sha256(body).hexdigest()
    fp = hashlib.sha256(fingerprint(body)).hexdigest() if fingerprint else sha
    ts = config.now()
    entry = {
        "fetched_at": ts.isoformat(timespec="seconds"),
        "source": source,
        "key": key,
        "url": url,
        "sha256": sha,
        "fingerprint": fp,
        "bytes": len(body),
        **({"meta": meta} if meta else {}),
    }

    if dedupe == "any":
        prev = next((e for e in reversed(read_manifest(source))
                     if e["key"] == key and e["status"] == "new"
                     and (e["sha256"] == sha or e.get("fingerprint", e["sha256"]) == fp)), None)
    else:
        prev = latest_for_key(source, key)
    if prev and (prev["sha256"] == sha or prev.get("fingerprint", prev["sha256"]) == fp):
        entry.update(status="unchanged", path=prev["path"])
        _append_manifest(source, entry)
        return SaveResult("unchanged", config.ROOT / prev["path"], sha, len(body))

    day_dir = _source_dir(source) / ts.strftime("%Y-%m-%d")
    base = day_dir / filename
    base.parent.mkdir(parents=True, exist_ok=True)
    stem, dot, ext = base.name.partition(".")
    target, n = base, 0
    while True:
        try:
            with target.open("xb") as f:  # exclusive create: never overwrite
                f.write(body)
            break
        except FileExistsError:
            n += 1
            suffix = ts.strftime("%H%M%S") + (f"-{n}" if n > 1 else "")
            target = base.with_name(f"{stem}__{suffix}{dot}{ext}")

    rel = str(target.relative_to(config.ROOT))
    entry.update(status="new", path=rel)
    _append_manifest(source, entry)
    return SaveResult("new", target, sha, len(body))


def save_json(source: str, key: str, filename: str, obj, **kw) -> SaveResult:
    body = (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()
    return save(source, key, filename, body, **kw)


def report(label: str, r: SaveResult) -> None:
    where = r.path.relative_to(config.ROOT) if r.path else "-"
    print(f"  [{r.status:>9}] {label}  ({r.bytes:,} B)  {where}")
