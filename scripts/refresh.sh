#!/usr/bin/env bash
# Refresh every source, rebuild interim data and the site data.
#   scripts/refresh.sh            fetch + normalise + build (no deploy)
#   scripts/refresh.sh --deploy   ...then a Vercel *preview* deploy of site/ (never --prod)
# Exits non-zero if any step fails.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

DEPLOY=0
for arg in "$@"; do
  case "$arg" in
    --deploy) DEPLOY=1 ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

PY=".venv/bin/python"   # the Makefile expects this venv (make setup, or python -m venv .venv)
if [ ! -x "$PY" ]; then echo "missing $PY: run 'make setup' first" >&2; exit 1; fi

START="$(TZ=Europe/London date +%Y-%m-%dT%H:%M:%S)"
echo "== refresh started $START (Europe/London)"

make all

echo
echo "== sources changed this run (manifest entries with status=new since $START)"
"$PY" - "$START" <<'PYEOF'
import json, sys
from pathlib import Path
start = sys.argv[1]
raw = Path("data/raw")
any_change = False
for m in sorted(raw.glob("*/manifest.jsonl")):
    new = []
    for line in m.read_text().splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        # fetched_at is ISO with offset in Europe/London; compare local wall-clock prefix
        if e.get("status") == "new" and e.get("fetched_at", "")[:19] >= start:
            new.append(e)
    if new:
        any_change = True
        keys = sorted({e["key"] for e in new if not e["key"].startswith("_meta/")})
        meta = sum(e["key"].startswith("_meta/") for e in new)
        label = ", ".join(keys[:5]) + (f" (+{len(keys) - 5} more)" if len(keys) > 5 else "")
        print(f"  {m.parent.name:<14} {len(new)} new file(s): {label or '-'}" + (f"  [+{meta} metadata]" if meta and keys else ""))
    else:
        print(f"  {m.parent.name:<14} unchanged")
if not any_change:
    print("  (no source changed)")
PYEOF

if [ "$DEPLOY" = 1 ]; then
  echo
  echo "== preview deploy (vercel, not production)"
  vercel deploy --cwd site --yes --archive=tgz
fi
echo "== refresh done"
