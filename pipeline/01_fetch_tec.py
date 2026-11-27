"""Fetch and snapshot the NESO TEC register (grid connection queue).

Only the latest edition is online, so every run archives it. The CKAN resource
record names the current file (e.g. tec-register-23-november-2026.csv); we keep
that filename and also snapshot the resource metadata.
"""
from __future__ import annotations

import sys
from pathlib import PurePosixPath
from urllib.parse import unquote, urlparse

import config
import snapshot as snap

SRC = "tec"
CFG = config.SOURCES[SRC]


def main() -> int:
    meta_url = f"{CFG['ckan']}/resource_show"
    res = snap.get_json(meta_url, params={"id": CFG["resource_id"]})["result"]
    snap.report("resource_show", snap.save_json(SRC, "_meta/resource", "_meta/resource.json", res, url=meta_url))

    url = res["url"]
    fname = unquote(PurePosixPath(urlparse(url).path).name)
    body = snap.get(url).content
    r = snap.save(SRC, "tec_register.csv", fname, body, url=url,
                  meta={"last_modified": res.get("last_modified"), "edition_file": fname},
                  dedupe="any")  # history also holds out-of-order Wayback backfills
    snap.report(fname, r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
