"""Find legal-challenge evidence for late planning decisions.

For each project whose decision stage ran past its statutory deadline, fetch and
archive its "project updates" page (data/raw/pins/<date>/pages/<ref>/project-updates.html),
split it into dated updates, and keep those mentioning a court, quashing or
redetermination. Output is a *candidate* list for hand review:

    data/classified/pins_legal_candidates.json

Nothing here changes a blocker. Confirmed cases are copied by hand, with the quoted
sentence, into data/manual/pins_overrides.csv.
"""
from __future__ import annotations

import html
import json
import re
import time

import config
import snapshot as snap

SRC = "pins"
UPDATES_URL = "https://national-infrastructure-consenting.planninginspectorate.gov.uk/projects/{ref}/project-updates"
OUT = config.CLASSIFIED / "pins_legal_candidates.json"
MIN_DECISION_OVERRUN = 1  # days

TERMS = re.compile(
    r"quash|redetermin|re-determin|judicial review|high court|court of appeal|supreme court|"
    r"legal challenge|claim for (?:judicial )?review|statutory challenge|"
    r"set aside|remitted|planning court|revok",
    re.I,
)


ITEM = re.compile(
    r'<h2 class="moj-timeline__title">\s*(.*?)\s*</h2>.*?'
    r'<div class="moj-timeline__description[^"]*">(.*?)</div>',
    re.S,
)


def clean(fragment: str) -> str:
    t = re.sub(r"<br\s*/?>", " ", fragment)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return re.sub(r"\s+", " ", t).strip()


def split_updates(body: bytes) -> list[tuple[str, str]]:
    """(update date, update text) for each entry in the page's timeline."""
    return [(clean(d), clean(txt)) for d, txt in ITEM.findall(body.decode("utf-8", "replace"))]


def sentences(body: str) -> list[str]:
    return [x.strip() for x in re.split(r"(?<=[.!?])\s+(?=[A-Z])", body) if x.strip()]


def main() -> int:
    projects = json.loads((config.INTERIM / "pins_projects.json").read_text())
    targets = []
    for p in projects:
        dec = next((s for s in p["stages"] if s["stage"] == "decision"), None)
        if dec and (dec["overrun_days"] or 0) >= MIN_DECISION_OVERRUN:
            targets.append((p, dec))
    print(f"{len(targets)} projects with a late decision")

    results = []
    for p, dec in sorted(targets, key=lambda t: -t[1]["overrun_days"]):
        ref = p["source_ref"]
        url = UPDATES_URL.format(ref=ref)
        key = f"pages/{ref}/project-updates.html"
        try:
            body = snap.get(url).content
        except RuntimeError as e:
            print(f"  ! {ref}: {e}")
            results.append({"ref": ref, "name": p["name"], "error": str(e)})
            continue
        res = snap.save(SRC, key, key, body, url=url, fingerprint=snap.html_text_fingerprint)
        time.sleep(config.POLITE_DELAY_S)

        hits = []
        n_updates = len(split_updates(body))
        for d, chunk in split_updates(body):
            for sent in sentences(chunk):
                if TERMS.search(sent):
                    hits.append({"update_date": d, "sentence": sent,
                                 "terms": sorted({m.group(0).lower() for m in TERMS.finditer(sent)})})
        results.append({
            "ref": ref, "name": p["name"], "decision_overrun_days": dec["overrun_days"],
            "decision_date": dec["end"], "url": url,
            "snapshot": str(res.path.relative_to(config.ROOT)) if res.path else None,
            "updates_parsed": n_updates,
            "hits": hits,
        })
        print(f"  {ref:10} +{dec['overrun_days']:>5}d  hits={len(hits):2}  {p['name'][:50]}")

    config.CLASSIFIED.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")
    n = sum(1 for r in results if r.get("hits"))
    print(f"{n} projects with candidate legal-challenge text -> {OUT.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
