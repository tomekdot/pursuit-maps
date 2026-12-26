# AGENTS.md

Guidance for coding agents working on **Pursuit Maps Pipeline**.

## Purpose

Automated pipeline tracking TrackMania² Pursuit / Goal Hunt maps from ManiaPlanet Feedback (page 106), enriching metadata from ManiaExchange (MX), and syncing maps, YES/NO votes, 5-Star votes, and notes to the **Pursuit Channels New** Google Sheet via a Google Apps Script (GAS) Web App. It also generates daily and periodic community reports.

## Repository Layout

- `pipeline/pipeline.py` — main CLI (`sync`, `votes`, `report`, `validate`, `missing`, `check-columns`, `check-notes`, `repair`, `repair-notes`).
- `pipeline/sheet_columns.py` — shared row-1 header resolution, column layout validation, value shape checks, and repair planning.
- `pipeline/periodic_report.py` — weekly/monthly community report generator and `vote_history.json` snapshot writer.
- `pipeline/gas-webapp/PursuitMaps.gs` — Apps Script webhook and in-sheet **Pursuit Maps** menu; writes rows and repairs columns.
- `pipeline/gas-webapp/test_pursuit_maps.js` — Node tests for the GAS script.
- `pipeline/tests/` — Python `unittest` suite.
- `pipeline/gas_runner.py` — standalone GAS client helper.
- `data/` — cached feedback, vote-history snapshots, missing-map reports, periodic state.
- `reports/` — periodic reports (`reports/periodic/YYYY-MM-DD.md`, `reports/latest_periodic.md`).
- `assets/thumbnails/` — cached thumbnails.
- `.github/workflows/` — daily CI pipeline and periodic report workflows.

## Sheet Schema

Row 1 headers are **authoritative**. Resolve columns by header label, never by hard-coded letters:

- Python: `sheet_columns.resolve_columns(labels)`
- GAS: `getColumnMap(sheet)`

Canonical headers and expected shapes:

| Header | Source | Shape / rule |
|---|---|---|
| `#` | auto | sequential integer |
| `Map name` | Feedback | text |
| `Author login` | MX | text |
| `Environment` | MX | text (`Stadium`, `Canyon`, `Valley`, `Lagoon`) |
| `Uploaded at` | MX | datetime `yyyy-mm-dd hh:mm:ss` |
| `UID` | Feedback | map UID string |
| `MapType` | MX | prefixed e.g. `TrackMania\PursuitArena`, `TrackMania\GoalHuntArena` |
| `YN Rating` | Feedback | `X.X/5` |
| `YN Votes` | Feedback | integer |
| `5-Star Avg` | Feedback | `X.X/5` |
| `5-Star Total` | Feedback | integer |
| `Notes` | manual | free text only; never vote counts or ratings |
| `MX URL` | MX | optional; clickable link, filled by `--action mx-links` |
| `MX Status` | MX | optional; `public` / `unlisted` / `unreleased` / `private` / `name match` / `not found` |

Writers must validate value shapes before writing. `Notes` is validated/repaired separately from the vote block. Legacy shifted rows are repaired with `--action repair --apply` or `Pursuit Maps → Fix shifted YN/5-Star columns`; leftover numeric Notes are handled by `--action repair-notes --apply` / `Fix Notes column only`.

## Important Behaviours & Pitfalls

- **GAS deployment:** saving `PursuitMaps.gs` in the editor does not update the live `/exec` Web App. Redeploy via **Deploy → Manage deployments → Edit → Version: New version → Deploy**.
- **GAS URL secret:** local `pipeline/gas_url.txt` is gitignored; CI uses repository secret `GAS_WEBAPP_URL`. Never commit the URL.
- **MX metadata:** MX `get_map_info/id/<UID>` returns `{}` for unlisted/removed maps. Some older rows in the sheet have blank author/environment/uploaded/MapType for this reason. Do not guess missing metadata blindly; recover it from verified historical sources by UID where possible.
- **MX links:** `--action mx-links` resolves each sheet UID with `get_map_info`, falls back to an exact-name search, and fills the optional `MX URL` / `MX Status` columns via GAS (`mx_links` action). A name match is not the same map: keep the `name match` status so nobody trusts the link as UID-verified. Resolved links are cached in `data/mx_links.json` (gitignored); not-found maps are retried every run. The daily workflow runs `mx-links` after `votes` so newly added sheet rows get their own links instead of inheriting a copied formula; GAS `performSync` also blanks MX URL / MX Status on brand-new rows (requires redeploy for the GAS change).
- **Per-map metadata backfill:** `action_sync` should fill empty metadata cells on existing rows from MX when available, using the GAS `existing` payload (keys C/D/E/G resolve by header name).
- **Periodic reports:**
  - Decode HTML entities (`html.unescape`) in names/authors/etc. before rendering; escape `|` in Markdown table cells (`clean_text`, `md_cell`).
  - "How Maps Are Being Rated Right Now" compares against the newest snapshot at or before `dt - 7 days` (weekly) or `dt - 28 days` (monthly), falling back to the oldest snapshot; include the snapshot appended by the current run.
  - `trend_movers` requires a non-zero rating in both snapshots and minimum 10 votes for the relevant rating system; otherwise deltas are ignored. Show vote counts in trend tables.
  - `MapType` counts strip a leading `TrackMania\` case-insensitively and merge variants.
  - `append_snapshot` skips appending only if every map is present and unchanged; a replaced map with the same count is still a change.
  - Outputs Markdown (`latest_periodic.md`, tables instead of block-character bars) plus a styled self-contained HTML dashboard (`latest_periodic.html`) and optional print-ready PDF (`--pdf` via local headless Chromium/Edge/Chrome; old PDF removed before export). Dated `.md`/`.html`/`.pdf` copies live under `reports/periodic/`.
  - Write files with context managers (`with open(...)`), not bare `open(...)`.
  - **Full moon cadence:** the periodic workflow runs daily with `--cadence full-moon --auto`; it writes the report and snapshot within a ~72 h window after the astronomical full moon (covers 1–2 day CI delays), once per full-moon date, and appends full-moon snapshots to untruncated `data/full_moon_history.json`. The report has a top `Maps That Need Attention` section (5★ only: low rating, falling rating, few votes, hidden gems; with Uploaded and Notes), a rarely-played maps list, and new-map statuses. `Community Favourites (YES/NO)` stays as an informational section at the end. Trends compare against the baseline snapshot, not the first snapshot ever.
- **Feedback parsing:** YES/NO and 5 STARS are separate rating systems on each map card. Most maps have only 5-Star votes; do not conflate them.
- **GAS payloads:** for large batches prefer POST JSON to the Web App. `sync` adds new rows in A..G and fills existing blanks; `votes` updates only vote columns resolved from headers.

## Testing

Run from repository root:

```bash
# Python (stdlib only)
python3 -m unittest discover -s pipeline/tests -v

# GAS script
node --test pipeline/gas-webapp/test_pursuit_maps.js
```

Node 24 is used in CI. Python CI covers 3.10–3.14 and runs `check-columns`, `check-notes`, and tests.

## CLI Quick Reference

```bash
python3 pipeline/pipeline.py                  # full run: sync + votes + report
python3 pipeline/pipeline.py --action sync
python3 pipeline/pipeline.py --action votes
python3 pipeline/pipeline.py --action report
python3 pipeline/pipeline.py --action missing
python3 pipeline/pipeline.py --action validate
python3 pipeline/pipeline.py --action check-columns
python3 pipeline/pipeline.py --action check-notes
python3 pipeline/pipeline.py --action repair             # preview
python3 pipeline/pipeline.py --action repair --apply     # write via GAS
python3 pipeline/pipeline.py --action repair-notes       # preview
python3 pipeline/pipeline.py --action repair-notes --apply
python3 pipeline/pipeline.py --action mx-links           # fill MX URL / MX Status
python3 pipeline/periodic_report.py --cadence weekly
python3 pipeline/periodic_report.py --cadence weekly --pdf
python3 pipeline/periodic_report.py --auto
```

## Git & Commits

- Default branch: `master`.
- Commit subjects follow lowercase conventional style with the exact scope `pursuit-maps` (same pattern as `flare-hunt` uses `(flare-hunt)`): `type(pursuit-maps): lowercase summary`. Types: `feat`, `fix`, `docs`, `test`, `chore`, `ci`, `refactor`, `style`, `perf`. Examples: `fix(pursuit-maps): repair half-shifted rows where column H already holds YN Rating`, `docs(pursuit-maps): rewrite README ...`. Do not rewrite older commits that lack the scope.
- Commits are SSH-signed; do not rewrite published history unless explicitly asked.
- Do not stage local tooling artifacts (`memory/`, `.memory/`, `pipeline/gas_url.txt`, caches, or temporary preview files).
