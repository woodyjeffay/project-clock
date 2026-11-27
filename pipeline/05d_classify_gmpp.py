"""Blocker classification for Major Projects narratives (optional LLM pass).

For each live GMPP project that is late, the department's own text (latest edition's
schedule narrative and delivery-confidence commentary) is classified into the fixed
blocker set, with a verbatim supporting quote.

Cache   data/classified/gmpp/<id>.json   one file per project, keyed by a hash of the input
        text; re-runs only call the model for new or changed text.
Review  data/classified/gmpp_blockers_review.csv
        decision column: accept | reject | <blocker> (accept with a corrected tag).
        Decisions survive re-runs while the input text is unchanged.
Publish 04_build.py uses ONLY rows with a decision. Nothing reaches the site unreviewed.

Every proposed quote must be an exact substring of the named input field; otherwise the
proposal is stored as invalid and never offered for acceptance.

Model calls use the Anthropic Python SDK (claude-opus-5-5, structured JSON output,
server-side refusal fallbacks). Credentials resolve the SDK's usual way (ANTHROPIC_API_KEY,
ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile). Without credentials, run with
--offline to rebuild the review file from the cache only.

Usage: python 05d_classify_gmpp.py [--offline] [--all-categories] [--limit N]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys

import pandas as pd

import config

PROJECTS = config.INTERIM / "gmpp_projects.json"
ROWS = config.INTERIM / "gmpp_rows.csv"
CACHE = config.CLASSIFIED / "gmpp"
REVIEW = config.CLASSIFIED / "gmpp_blockers_review.csv"
MODEL = "claude-opus-5-5"
PROMPT_VERSION = "v1"

BLOCKER_DEFS = {
    "planning_consent": "waiting for planning permission, a development consent order, environmental or other statutory consents",
    "ministerial_decision": "waiting for a minister / Secretary of State / Treasury approval or decision (business case approval counts)",
    "legal_challenge": "court case, judicial review, legal dispute",
    "grid_connection": "waiting for an electricity grid connection or network capacity",
    "funding_spending_review": "funding not available, spending review, budget reprofiling, affordability",
    "delivery_contractor": "construction or supplier problems: contractor performance, supply chain, technical or engineering issues, design changes, productivity, skills, inflation in delivery",
    "policy_political": "policy change, change of government priorities, scope set by ministers, political decision to pause/rephase",
    "left_portfolio_or_cancelled": "project cancelled, closed or stopped",
    "unknown": "the text gives no reason for the delay",
}
SYSTEM = (
    "You classify why UK government major projects are late, using only the department's own text. "
    "Pick exactly one blocker from the fixed list: the main reason the end date moved or the project is behind. "
    "Support it with one quote copied character-for-character from one input field (a sentence or clause, under 60 words). "
    "If the text gives no reason for delay, answer 'unknown' with an empty quote. Do not infer causes the text does not state.\n\n"
    "Blockers:\n" + "\n".join(f"- {k}: {v}" for k, v in BLOCKER_DEFS.items())
)
SCHEMA = {
    "type": "object",
    "properties": {
        "blocker": {"type": "string", "enum": list(BLOCKER_DEFS)},
        "quote": {"type": "string"},
        "field": {"type": "string"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "rationale": {"type": "string"},
    },
    "required": ["blocker", "quote", "field", "confidence", "rationale"],
    "additionalProperties": False,
}
REVIEW_COLS = ["id", "name", "department", "delay_days", "proposed_blocker", "confidence", "quote", "field",
               "rationale", "method", "input_sha", "decision", "reviewer_note",
               "agent_recommendation", "agent_quote", "agent_note"]  # agent_*: second-opinion review, kept like decisions


def safe(pid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", pid)


def inputs_for(project: dict, rows: pd.DataFrame) -> dict[str, str]:
    """Latest edition's narrative fields, keyed 'field@edition'."""
    ed = project["last_edition"]
    ids = set(project["source_ids"])
    r = rows[(rows.edition == ed) & ((rows.source_id.isin(ids)) | (rows.name == project["name"]))]
    if r.empty:
        return {}
    row = r.iloc[0]
    out = {}
    for f in ("schedule_narrative", "dca_commentary"):
        txt = (row.get(f) or "").strip()
        if txt and not re.match(r"^(section \d+|exempt)", txt, re.I):
            out[f"{f}@{ed}"] = txt
    return out


def sha(inputs: dict) -> str:
    return hashlib.sha256((PROMPT_VERSION + json.dumps(inputs, sort_keys=True)).encode()).hexdigest()[:16]


def validate(result: dict, inputs: dict) -> dict:
    """Quote must be an exact substring of the named field (whitespace-normalised)."""
    norm = lambda s: re.sub(r"\s+", " ", s or "").strip()
    if result["blocker"] == "unknown":
        result["valid"] = True
        return result
    field_text = inputs.get(result["field"], "")
    q = norm(result["quote"])
    result["valid"] = bool(q) and q in norm(field_text)
    return result


def call_model(client, project: dict, inputs: dict) -> dict:
    body = (f"Project: {project['name']} ({project['department']})\n"
            f"End date moved from {project['baseline_date']} to {project['forecast_date']}.\n\n"
            + "\n\n".join(f"<field name=\"{k}\">\n{v}\n</field>" for k, v in inputs.items()))
    resp = client.beta.messages.create(
        model=MODEL,
        max_tokens=2000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=SYSTEM,
        messages=[{"role": "user", "content": body}],
    )
    if resp.stop_reason == "refusal":
        return {"blocker": "unknown", "quote": "", "field": "", "confidence": "low",
                "rationale": "model declined", "refused": True}
    text = next(b.text for b in resp.content if b.type == "text")
    out = json.loads(text)
    out["served_by"] = resp.model
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="no model calls; rebuild review file from cache")
    ap.add_argument("--all-categories", action="store_true", help="not just Infrastructure and Construction")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    projects = json.loads(PROJECTS.read_text())
    rows = pd.read_csv(ROWS, dtype=str, keep_default_na=False)
    rows["source_id"] = rows["source_id"].str.upper().str.replace(r"^DH_", "DOH_", regex=True)
    targets = [p for p in projects if p["status"] == "in_portfolio" and (p["delay_days"] or 0) > 0
               and (args.all_categories or p["sector"] == "Infrastructure and Construction")]
    targets.sort(key=lambda p: -p["delay_days"])
    if args.limit:
        targets = targets[: args.limit]

    client = None
    if not args.offline:
        try:
            import anthropic
            client = anthropic.Anthropic()
        except Exception as e:  # missing SDK or credentials
            print(f"no model client ({e}); use --offline", file=sys.stderr)
            return 2

    CACHE.mkdir(parents=True, exist_ok=True)
    stats = {"cached": 0, "called": 0, "missing": 0, "invalid": 0, "no_text": 0}
    proposals = []
    for p in targets:
        inputs = inputs_for(p, rows)
        if not inputs:
            stats["no_text"] += 1
            continue
        key = sha(inputs)
        path = CACHE / f"{safe(p['id'])}.json"
        cached = json.loads(path.read_text()) if path.exists() else None
        if cached and cached.get("input_sha") == key:
            entry = cached
            stats["cached"] += 1
        elif client:
            try:
                result = validate(call_model(client, p, inputs), inputs)
            except TypeError as e:  # raised by the SDK when no credentials can be resolved
                print(f"no Claude API credentials ({e}); re-run with --offline", file=sys.stderr)
                return 2
            entry = {"id": p["id"], "input_sha": key, "inputs": inputs, "result": result,
                     "method": f"api:{result.get('served_by', MODEL)}", "prompt_version": PROMPT_VERSION}
            path.write_text(json.dumps(entry, indent=1, ensure_ascii=False) + "\n")
            stats["called"] += 1
        else:
            stats["missing"] += 1
            continue
        if not entry["result"].get("valid"):
            stats["invalid"] += 1
        proposals.append((p, entry))

    # Merge with existing review decisions (kept while the input text is unchanged).
    prior = {}
    if REVIEW.exists():
        with REVIEW.open(newline="") as f:
            prior = {(r["id"], r["input_sha"]): r for r in csv.DictReader(f)}
    with REVIEW.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=REVIEW_COLS)
        w.writeheader()
        for p, e in proposals:
            res = e["result"]
            old = prior.get((p["id"], e["input_sha"]), {})
            w.writerow({
                "id": p["id"], "name": p["name"], "department": p["department"], "delay_days": p["delay_days"],
                "proposed_blocker": res["blocker"] if res.get("valid") else "INVALID_QUOTE",
                "confidence": res.get("confidence"), "quote": res.get("quote"), "field": res.get("field"),
                "rationale": res.get("rationale"), "method": e.get("method"), "input_sha": e["input_sha"],
                "decision": old.get("decision", ""), "reviewer_note": old.get("reviewer_note", ""),
                **{k: old.get(k, "") for k in ("agent_recommendation", "agent_quote", "agent_note")},
            })
    print(f"{len(targets)} target projects: {stats}")
    print(f"review file -> {REVIEW.relative_to(config.ROOT)} ({len(proposals)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
