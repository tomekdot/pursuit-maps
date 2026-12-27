# Pursuit Maps Pipeline

Automated synchronization and analytics pipeline that tracks TrackMania² Pursuit maps from [ManiaPlanet Feedback (page 106)](https://feedback.prod.live.maniaplanet.com/votes/display/106), enriches metadata from ManiaExchange, and syncs map and vote data to Google Sheets with zero manual data entry.

## Architecture

```text
ManiaPlanet Feedback (page 106) + ManiaExchange
                      │
                      ▼
            pipeline/pipeline.py
                      │
                      ├──► Google Apps Script (PursuitMaps.gs) ──► Google Sheets
                      └──► Snapshots & Reports (data/, reports/)
```

## Features

- **Automated Map Discovery:** Compares Feedback against the target sheet to detect missing maps, appends new entries, and keeps column `A` numbered sequentially.
- **Daily Vote Tracking:** Updates YES/NO ratings, 5-Star averages, and vote totals while archiving time-series snapshots in `data/vote_history.json`.
- **Daily & Periodic Reporting:** Generates daily vote-change digests (`vote_report.md`) and periodic community reports (`reports/latest_periodic.md`, plus styled `.html` and `.pdf` versions) covering top-rated maps, risers/fallers, rating momentum, and environment/mode/author breakdowns.
- **Header-Safe Writes & Validation:** Resolves columns dynamically from row 1 headers (`pipeline/sheet_columns.py` in Python, `getColumnMap()` in `PursuitMaps.gs`) and enforces per-column data shapes so ratings, vote counts, and manual notes cannot overwrite each other.
- **CI Automation:** Runs daily at **05:00 UTC** via GitHub Actions (`.github/workflows/pipeline.yml`).

## Repository Structure

```text
pursuit-maps/
├── pipeline/
│   ├── pipeline.py              # Main CLI (sync, votes, report, validate, repair)
│   ├── periodic_report.py       # Periodic community digest generator
│   ├── sheet_columns.py         # Header-based column resolution and shape checks
│   ├── gas_runner.py            # Google Apps Script Web App client
│   └── gas-webapp/
│       ├── PursuitMaps.gs       # Google Apps Script deployed to the target Sheet
│       └── README.md            # Detailed GAS deployment guide
├── data/
│   ├── feedback_full.json       # Cached Feedback dataset
│   ├── feedback_full_json       # Pipeline Feedback cache
│   ├── vote_history.json        # Time-series vote snapshots
│   └── missing_maps.json        # Maps on Feedback missing from Sheets
├── vote_report.md               # Latest daily vote-change report
├── reports/
│   ├── periodic/                # Dated community reports (YYYY-MM-DD.md/.html/.pdf)
│   ├── latest_periodic.md       # Latest community report (Markdown)
│   ├── latest_periodic.html     # Styled HTML report (Save as PDF button)
│   └── latest_periodic.pdf      # Print-ready PDF export
├── assets/thumbnails/           # Cached map thumbnails
├── docs/                        # Additional project documentation
└── .github/workflows/
    └── pipeline.yml             # Daily scheduled workflow (05:00 UTC)
```

## Setup

### 1. Prerequisites

- **Python 3** (for local execution of `pipeline/*.py`)
- Access to the target Google Sheet with Google Apps Script enabled

### 2. Google Apps Script (GAS) Deployment

1. Open the target Google Sheet → **Extensions → Apps Script**.
2. Paste the contents of `pipeline/gas-webapp/PursuitMaps.gs` and save.
3. Click **Deploy → New deployment → Web app**:
   - **Execute as:** `Me`
   - **Who has access:** `Anyone`
4. Store the generated **Web app URL**:
   - **Local runs:** save it in `pipeline/gas_url.txt`
   - **GitHub Actions:** add it as repository secret `GAS_WEBAPP_URL`

> **Important:** Whenever you update `PursuitMaps.gs`, redeploy the existing Web App via **Deploy → Manage deployments → Edit → Version: New version → Deploy**. Simply saving the file does not update the live `GAS_WEBAPP_URL`.

## Usage

Run all commands from the repository root:

### Core Pipeline

```bash
python3 pipeline/pipeline.py                  # Full run (sync + votes + report)
python3 pipeline/pipeline.py --action sync    # Add new maps and update votes
python3 pipeline/pipeline.py --action votes   # Update vote columns only
python3 pipeline/pipeline.py --action report  # Generate vote-change report
python3 pipeline/pipeline.py --action missing # Report maps missing from Sheets
python3 pipeline/pipeline.py --action mx-links # Fill MX URL / MX Status columns
```

### Validation & Quality Checks

```bash
python3 pipeline/pipeline.py --action validate       # General data quality checks
python3 pipeline/pipeline.py --action check-columns  # Validate sheet values against row 1 headers
python3 pipeline/pipeline.py --action check-notes    # Validate Notes column (text only, no vote counts)
```

### Repair & Recovery

Preview fixes in dry-run mode first, then pass `--apply` to execute via GAS:

```bash
python3 pipeline/pipeline.py --action repair                # Preview shifted-column repair
python3 pipeline/pipeline.py --action repair --apply        # Apply shifted-column repair via GAS
python3 pipeline/pipeline.py --action repair-notes          # Preview clearing vote counts from Notes
python3 pipeline/pipeline.py --action repair-notes --apply  # Clear stray vote counts from Notes via GAS
```

### Periodic Community Reports

```bash
python3 pipeline/periodic_report.py --cadence weekly  # Generate weekly digest (MD + HTML)
python3 pipeline/periodic_report.py --cadence full-moon --auto  # Generate once per full moon (~72 h CI window)
python3 pipeline/periodic_report.py --cadence full-moon --force --no-snapshot --pdf  # Local full-moon preview
python3 pipeline/periodic_report.py --cadence season --force --no-snapshot --pdf    # Spring/summer/autumn/winter report
python3 pipeline/periodic_report.py --cadence year --force --no-snapshot --pdf      # Yearly recap (current year, or last year in January)
python3 pipeline/periodic_report.py --auto            # Generate only if due (used in CI)
python3 pipeline/periodic_report.py --cadence weekly --pdf  # Also export PDF via headless browser
python3 pipeline/periodic_report.py --cadence monthly --pdf # Monthly report + PDF
```

Seasonal and yearly editions use the same magazine engine with a matching accent theme (spring emerald, summer amber, autumn terracotta, winter ice-blue, yearly gold). They are written to `reports/seasonal/{year}-{spring|summer|autumn|winter}.{md,html,pdf}` and `reports/yearly/{year}.{md,html,pdf}`, with `reports/latest_seasonal.*` and `reports/latest_yearly.*` pointing at the newest edition. Season/year baselines use the start of the season or year when history reaches it; otherwise the oldest available snapshot is used and labelled in the report. Full-moon, seasonal and yearly snapshots are kept in untruncated history files (`data/full_moon_history.json`, `data/period_history.json`).

Open `reports/latest_periodic.html` for the styled dashboard-style report with charts, or use its **Save as PDF** button. The report starts with **Maps That Need Attention** (5-Star only: low rating, falling rating, few votes, hidden gems, with author summary, uploaded date, and Notes/Feedback), followed by rankings, rarely played maps, rating trends, and new maps. The periodic GitHub Actions workflow checks daily and generates on the full moon date (or up to ~2 days later if CI is delayed) and on the first run of each new season (plus the yearly recap in December/January). It writes untruncated full-moon and season/year snapshots and exports PDFs automatically. A failed PDF export now returns a non-zero exit status and removes the stale PDF.

## Sheet Schema & Data Integrity

| Column | Header | Source | Expected Format / Rules |
|--------|--------|--------|-------------------------|
| `A` | `#` | Auto-numbering | Sequential integer |
| `B` | `Map name` | Feedback | Text |
| `C` | `Author login` | ManiaExchange | Text |
| `D` | `Environment` | ManiaExchange | Text |
| `E` | `Uploaded at` | ManiaExchange | Datetime (`yyyy-mm-dd hh:mm:ss`) |
| `F` | `UID` | Feedback | Map UID string |
| `G` | `MapType` | ManiaExchange | Text |
| `H` | `YN Rating` | Feedback YES/NO | Rating (`X.X/5`) |
| `I` | `YN Votes` | Feedback YES/NO | Integer count |
| `J` | `5-Star Avg` | Feedback 5-Star | Rating (`X.X/5`) |
| `K` | `5-Star Total` | Feedback 5-Star | Integer count |
| `L` | `Notes` | Manual | Free text only (never a vote count) |
| `M` | `MX URL` | ManiaExchange | Optional: clickable link to the MX page, filled by `--action mx-links` |
| `N` | `MX Status` | ManiaExchange | Optional: `public`, `unlisted`, `unreleased`, `private`, `name match` or `not found` |

### Safeguards

- **Header-Driven Mapping:** Columns are resolved dynamically by row 1 header names rather than hard-coded column letters (`pipeline/sheet_columns.py` and `getColumnMap()` in `PursuitMaps.gs`).
- **Write-Time Shape Validation:** Ratings (`X.X/5`) can only be written to `YN Rating` / `5-Star Avg`, integer counts only to `YN Votes` / `5-Star Total`, and `Notes` accepts text only.
- **In-Sheet Maintenance Menu:** After deploying `PursuitMaps.gs`, the **Pursuit Maps** menu in Google Sheets provides quick maintenance actions:
  - `Pursuit Maps → Check Notes column`
  - `Pursuit Maps → Fix Notes column only`
  - `Pursuit Maps → Fix shifted YN/5-Star columns` (migrates legacy shifted rows while preserving real notes such as `no OffZone wall`)
- **MX Links & Visibility:** `--action mx-links` looks each sheet UID up on ManiaExchange (`get_map_info`), falls back to an exact map-name search when the UID is unknown, and fills the optional `MX URL` / `MX Status` columns. `MX URL` is a clickable `HYPERLINK` formula; `MX Status` reports whether the map is `public`, `unlisted`, `unreleased`, `private`, only a `name match` (same name, different UID - the link may point at another map version) or `not found`. Resolved links are cached in `data/mx_links.json`; failures are retried on the next run. The daily workflow runs `--action mx-links` after votes so newly discovered maps get their own link and status immediately. GAS `performSync` also clears copied MX cells on new rows; redeploy the Web App for that extra safeguard.

## Automation (GitHub Actions)

The workflow in `.github/workflows/pipeline.yml` runs automatically every day at **05:00 UTC**. Ensure `GAS_WEBAPP_URL` is configured in repository secrets before enabling scheduled runs.

## Troubleshooting

- **Changes in `PursuitMaps.gs` have no effect:** Create a **New version** under **Deploy → Manage deployments** in Apps Script; saving alone leaves the old deployment active.
- **Column mismatch errors on `check-columns` / `check-notes`:** Run `--action repair` (or `--action repair-notes`) to preview affected rows, then re-run with `--apply` or trigger the fix from the **Pursuit Maps** menu in Google Sheets.
- **GAS client fails locally:** Verify `pipeline/gas_url.txt` contains the active `/exec` Web App URL and that deployment access is set to `Anyone`.

## Project Governance

- **License:** MIT — see [LICENSE](LICENSE)
- **Contributing:** see [CONTRIBUTING.md](CONTRIBUTING.md)
- **Security:** see [SECURITY.md](SECURITY.md)
