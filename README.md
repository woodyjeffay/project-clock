# Project Clock

Tracks how late UK infrastructure projects are against a date someone promised, and what's holding them back. Public data only.

## Pipeline
```
make setup     # venv + deps (uv)
make fetch     # pipeline/01_fetch_{pins,repd,tec,gmpp}.py
make inspect   # row counts + samples from latest snapshots
```

### Raw archive (`data/raw/<source>/`)
- `<YYYY-MM-DD>/<file>`: raw bytes as fetched. **Files are never overwritten or deleted.**
- `manifest.jsonl`: append-only log of every fetch (url, sha256, bytes, status).
- If a fetch is byte-identical to the latest archived copy of that file, nothing new is written. A row with status `unchanged` records that the source was checked.
- GOV.UK `/media/<id>/` assets are content-addressed, so they are downloaded only once.

| source | what | refresh |
|---|---|---|
| `gmpp` | Major Projects Portfolio, every edition 2013–2026 (via GOV.UK content API) | annual |
| `pins` | Planning Inspectorate NSIP register | live |
| `planning_data` | planning.data.gov.uk `infrastructure-project` (cross-check, geometry) | daily |
| `repd` | Renewable Energy Planning Database (link discovered each run) | quarterly |
| `tec` | NESO TEC register (only latest online, so snapshot every run) | twice weekly |

## Wayback backfill (`make backfill`)
Only the latest TEC edition is online, so slip in the grid queue needs older editions.
`pipeline/06_backfill_tec_wayback.py` asks the Wayback Machine CDX API for every capture
of the register under its known URL families (`api.neso.energy` download links, which 302 to
a signed Cloudflare R2 URL; the R2 objects themselves; the older `data.nationalgrideso.com` /
`api.nationalgrideso.com` portal), downloads each distinct capture in raw form
(`web.archive.org/web/<ts>id_/<url>`), rejects anything that isn't the TEC CSV, and archives
the rest under the normal `tec_register.csv` key (path `data/raw/tec/<day>/wayback/...`,
meta `source: wayback`, `wayback_timestamp`, `edition_file`).
- Polite: >= 1.5 s between requests, backoff on 429/5xx, `--max-captures` (default 60; `make backfill MAX=20`).
- Resumable: archived captures (manifest meta) and rejected/duplicate ones
  (`data/interim/tec_wayback_seen.json`) are skipped next run.
- Dedupe is against every archived copy (`snapshot.save(..., dedupe="any")`), so identical
  bytes are never stored twice even when editions arrive out of order.
- `05b_normalise_tec.py` orders editions by the date in the filename (`23-november-2026` or
  `27-09-2024`), else the Wayback capture date, else the fetch date. Older column spellings go in
  `COLUMN_ALIASES`; an edition without a Project ID column is skipped for slip (rows can't be
  matched across editions without it).
- Differences found in old editions (all handled in `05b_normalise_tec.py`):
  `MW Effective From` is `YYYY/MM/DD` or `YYYY-MM-DD` in 2023-2025 (and 11 Sep 2026) editions,
  `D/M/YYYY` now; 2023 editions use 15-character Salesforce Project IDs (converted to the
  18-character form); `Project Number` is missing before Dec 2023 (`Project No` in Dec 2023);
  `Gate` only exists from 2026. A CKAN download URL redirects to whatever edition was current
  when captured, so the edition name comes from the redirect target, not the requested URL.
- Stages are keyed by Project ID + Stage. When NESO re-cuts a project's stages, the slip is
  kept but marked `slip_basis: stage_restructured` (site flag `stage_restructured`).

## Scheduled refresh (`make refresh`)
`scripts/refresh.sh` runs `make all` (fetch every source, normalise, build), exits non-zero on
any failure, and prints which sources wrote new files this run. `scripts/refresh.sh --deploy`
additionally runs `vercel deploy --cwd site --yes --archive=tgz` (a preview deploy; never `--prod`).

`.github/workflows/refresh.yml` runs it daily at 06:30 UTC (06:30 UK in winter, 07:30 in summer;
TEC changes twice weekly, PINS is live, REPD quarterly, GMPP annual) and on manual dispatch,
then commits `data/raw`, `data/interim` and `site/data` back with the `github-actions[bot]`
identity using the default `GITHUB_TOKEN` (`contents: write`). A preview deploy runs only when a
`VERCEL_TOKEN` repository secret exists.
