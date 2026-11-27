"""Fetch and snapshot every Government Major Projects Portfolio data edition.

Discovery uses the GOV.UK content API: collection -> publications -> attachments.
Asset URLs under /media/<id>/ are content-addressed, so an asset already archived
is not downloaded again. Publication metadata JSON is snapshotted on every run
(deduplicated by content) so we notice re-issued or corrected files.
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import PurePosixPath
from urllib.parse import unquote, urlparse

import config
import snapshot as snap

SRC = "gmpp"
CFG = config.SOURCES[SRC]
ASSET_RE = re.compile(r"https://assets\.publishing\.service\.gov\.uk/[^\s\"'<>]+")


def is_data(url: str, content_type: str | None) -> bool:
    ext = PurePosixPath(urlparse(url).path).suffix.lower()
    return ext in CFG["data_extensions"] or (content_type or "") in CFG["data_content_types"]


def attachments(pub: dict) -> list[dict]:
    details = pub.get("details", {})
    out = [
        {"url": a["url"], "content_type": a.get("content_type"), "title": a.get("title")}
        for a in details.get("attachments", [])
        if a.get("url")
    ]
    if not out:  # very old pages: links only in the body HTML
        html = " ".join(str(x) for x in details.get("documents", [])) + str(details.get("body", ""))
        out = [{"url": u, "content_type": None, "title": None} for u in sorted(set(ASSET_RE.findall(html)))]
    return [a for a in out if is_data(a["url"], a["content_type"])]


def main() -> int:
    coll_url = config.GOVUK_CONTENT_API + CFG["collection"]
    coll = snap.get_json(coll_url)
    snap.report("collection", snap.save_json(SRC, "_meta/collection", "_meta/collection.json", coll, url=coll_url))

    docs = coll["links"].get("documents", [])
    print(f"{len(docs)} publications in collection")
    found_urls: set[str] = set()
    counts = {"new": 0, "unchanged": 0, "skipped_seen_url": 0, "errors": 0}

    for d in docs:
        slug = d["base_path"].rsplit("/", 1)[-1]
        pub_url = config.GOVUK_CONTENT_API + d["base_path"]
        try:
            pub = snap.get_json(pub_url)
        except RuntimeError as e:
            print(f"  ! {slug}: {e}", file=sys.stderr)
            counts["errors"] += 1
            continue
        snap.save_json(SRC, f"_meta/{slug}", f"_meta/{slug}.json", pub, url=pub_url)
        time.sleep(config.POLITE_DELAY_S)

        for a in attachments(pub):
            url = a["url"]
            found_urls.add(url)
            if snap.seen_url(SRC, url):
                counts["skipped_seen_url"] += 1
                continue
            fname = unquote(PurePosixPath(urlparse(url).path).name)
            body = snap.get(url).content
            r = snap.save(
                SRC, f"{slug}/{fname}", f"{slug}/{fname}", body, url=url,
                meta={"publication": d["base_path"], "title": a["title"],
                      "public_updated_at": pub.get("public_updated_at")},
            )
            counts[r.status] += 1
            snap.report(f"{slug}/{fname}", r)
            time.sleep(config.POLITE_DELAY_S)

    missing = [u for u in CFG["known_files"] if u not in found_urls]
    for u in missing:
        print(f"  ! known file not found via discovery: {u}", file=sys.stderr)
    print(f"gmpp: {counts}, data files discovered: {len(found_urls)}")
    return 1 if missing or counts["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
