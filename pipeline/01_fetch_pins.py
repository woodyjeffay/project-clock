"""Fetch and snapshot the Planning Inspectorate NSIP register (live CSV), plus the
planning.data.gov.uk `infrastructure-project` dataset for cross-checking/geometry."""
from __future__ import annotations

import csv
import sys
import time

import config
import snapshot as snap


def fetch(source: str) -> None:
    cfg = config.SOURCES[source]
    r = snap.get(cfg["url"])
    fp = snap.csv_fingerprint_ignoring(*cfg["volatile_columns"]) if cfg.get("volatile_columns") else None
    res = snap.save(
        source, cfg["filename"], cfg["filename"], r.content, url=cfg["url"], fingerprint=fp,
        meta={"last_modified": r.headers.get("Last-Modified"), "etag": r.headers.get("ETag")},
    )
    snap.report(f"{source}/{cfg['filename']}", res)


PROJECT_PAGE = "https://national-infrastructure-consenting.planninginspectorate.gov.uk/projects/{ref}"


def fetch_override_pages() -> None:
    """Archive the project pages cited as evidence in data/manual/pins_overrides.csv.
    (Scraping every project's documents is phase 2.)"""
    path = config.MANUAL / "pins_overrides.csv"
    if not path.exists():
        return
    with path.open(newline="") as f:
        refs = sorted({row["project_reference"] for row in csv.DictReader(f)})
    for ref in refs:
        for page, suffix in (("project-info", ""), ("project-updates", "/project-updates")):
            url = PROJECT_PAGE.format(ref=ref) + suffix
            key = f"pages/{ref}/{page}.html"
            res = snap.save("pins", key, key, snap.get(url).content, url=url,
                            fingerprint=snap.html_text_fingerprint)
            snap.report(key, res)
            time.sleep(config.POLITE_DELAY_S)


def main() -> int:
    fetch("pins")
    fetch("planning_data")
    fetch_override_pages()
    return 0


if __name__ == "__main__":
    sys.exit(main())
