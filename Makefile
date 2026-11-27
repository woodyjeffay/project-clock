PY := .venv/bin/python

.PHONY: setup fetch inspect normalise scan-legal gmpp energy classify build all backfill refresh
setup:
	uv venv -q .venv && uv pip install -q -p .venv -r requirements.txt
fetch:
	cd pipeline && for s in pins repd tec gmpp; do ../$(PY) 01_fetch_$$s.py || exit 1; done
inspect:
	cd pipeline && ../$(PY) inspect_raw.py
normalise:
	cd pipeline && ../$(PY) 02_normalise_pins.py
scan-legal:   # candidates for hand review -> data/classified/pins_legal_candidates.json
	cd pipeline && ../$(PY) 02b_scan_pins_legal.py
gmpp:         # load every edition, link across years, compute end-date history
	cd pipeline && ../$(PY) 03_gmpp_load.py && ../$(PY) 03b_gmpp_link.py
build:        # site/data/projects.json + per-project detail files
	cd pipeline && ../$(PY) 04_build.py
energy:       # renewables (time in stage), grid queue, REPD<->TEC join + rule-based blockers
	cd pipeline && ../$(PY) 05_normalise_repd.py && ../$(PY) 05b_normalise_tec.py && ../$(PY) 05c_join_grid.py
classify:     # optional LLM pass over Major Projects narratives (needs Claude API credentials)
	cd pipeline && ../$(PY) 05d_classify_gmpp.py
all: fetch normalise gmpp energy build
backfill:     # older TEC editions from the Wayback Machine (resumable; MAX=60 per run)
	cd pipeline && ../$(PY) 06_backfill_tec_wayback.py --max-captures $(or $(MAX),60)
refresh:      # make all + summary of changed sources (scripts/refresh.sh --deploy for a preview deploy)
	scripts/refresh.sh
