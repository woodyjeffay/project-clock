"""Fetch and snapshot the Renewable Energy Planning Database (quarterly).

The filename changes every quarter, so the current CSV link is read from the
publication's GOV.UK content API record rather than hard-coded.
"""
from __future__ import annotations

import sys
from pathlib import PurePosixPath
from urllib.parse import unquote, urlparse

import config
import snapshot as snap

SRC = "repd"


def main() -> int:
    pub_url = config.GOVUK_CONTENT_API + config.SOURCES[SRC]["publication"]
    pub = snap.get_json(pub_url)
    snap.report("publication", snap.save_json(SRC, "_meta/publication", "_meta/publication.json", pub, url=pub_url))

    csvs = [a for a in pub["details"].get("attachments", [])
            if a.get("content_type") == "text/csv" or a.get("url", "").lower().endswith(".csv")]
    if not csvs:
        print("! no CSV attachment found on REPD publication", file=sys.stderr)
        return 1
    a = csvs[0]
    url = a["url"]
    fname = unquote(PurePosixPath(urlparse(url).path).name)
    if snap.seen_url(SRC, url):
        print(f"  [  current] {fname} already archived")
        return 0
    body = snap.get(url).content
    # Logical key is stable across quarters so unchanged re-uploads are de-duplicated.
    r = snap.save(SRC, "repd.csv", fname, body, url=url,
                  meta={"title": a.get("title"), "public_updated_at": pub.get("public_updated_at")})
    snap.report(fname, r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
