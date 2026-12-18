# 🏎️ Pursuit Maps Pipeline

**Automated pipeline** that tracks maps from [ManiaPlanet Feedback (page 106)](https://feedback.prod.live.maniaplanet.com/votes/display/106) and syncs them to Google Sheets.

**Main goal**: when a new map appears on feedback — it's automatically added to Sheets, no manual work.

## ✨ What it does

- 🔍 **New map detection** — compares feedback with Sheets, finds missing maps
- 📥 **Auto-add** — new maps pushed to Sheets via GAS Web App
- 📊 **Vote tracking** — YES/NO rating, 5-Star avg, vote counts — refreshed daily
- 📈 **Change reports** — what changed in votes, which maps rose/fell
- 🌙 **Periodic community reports** — weekly (~every 4 moon phases) digest: best/popular/most-improved maps, how ratings shift over time, which maps are being actively rated ("commonly played" proxy via vote growth), plus environment/mode/author breakdowns with ASCII charts
- 🕐 **Full automation** — GitHub Actions at 5:00 UTC daily, zero manual work
- 📅 **Sequential numbering** — column A renumbered after each sync, new maps appended at end

## 🗂️ Structure

```
pursuit-maps/
├── pipeline/                    # 🚀 Main script
│   ├── pipeline.py              # 🔧 sync + votes + report + validate + missing
│   ├── gas_runner.py            # 📡 GAS Web App client
│   └── gas-webapp/
│       ├── PursuitMaps.gs       # ⚡ Deploy once in Sheet (Apps Script)
│       └── README.md            # 📖 GAS setup guide
├── data/                        # 💾 Cache and history
│   ├── feedback_full.json       # Feedback cache (253 maps)
│   ├── feedback_full_json       # Pipeline feedback cache (no dot)
│   ├── vote_history.json        # Vote snapshots (time-series for trends)
│   ├── missing_maps.json        # Missing maps report
│   └── vote_report.md           # Change report
├── reports/                     # 🌙 Periodic community reports
│   ├── periodic/                # Dated reports (YYYY-MM-DD.md)
│   └── latest_periodic.md       # Always the newest report
├── docs/                        # 📖 Documentation
├── assets/thumbnails/           # 🖼️ 248 map thumbnails
└── .github/workflows/
    └── pipeline.yml             # ⏰ Cron: daily 5:00 UTC
```

## 🚀 Usage

```bash
python3 pipeline/pipeline.py                     # Full pipeline (sync + votes + report)
python3 pipeline/pipeline.py --action sync       # Add new maps + update votes
python3 pipeline/pipeline.py --action votes      # Update votes only
python3 pipeline/pipeline.py --action report     # Generate vote change report
python3 pipeline/pipeline.py --action missing    # Report missing maps
python3 pipeline/pipeline.py --action validate   # Data quality checks
python3 pipeline/pipeline.py --action check-columns  # Validate sheet values against row 1 headers
python3 pipeline/pipeline.py --action check-notes    # Validate the Notes column on its own (text only)
python3 pipeline/pipeline.py --action repair         # Preview the column-shift repair (add --apply to run via GAS)
python3 pipeline/pipeline.py --action repair-notes   # Preview clearing vote counts from Notes (add --apply)
python3 pipeline/periodic_report.py --cadence weekly   # Generate weekly community report
python3 pipeline/periodic_report.py --auto             # Only if due (use in CI)
```

## ⚡ GAS Setup (once)

1. Open Sheet → Extensions → Apps Script
2. Paste `pipeline/gas-webapp/PursuitMaps.gs`
3. Deploy → New deployment → Web app
   - Execute as: **Me**
   - Who has access: **Anyone**
4. Save the Web App URL:
   - Local: `pipeline/gas_url.txt`
   - GitHub: Secret `GAS_WEBAPP_URL`

## 📋 Sheet Columns

| Column | Name | Source |
|--------|------|--------|
| A | # | Auto-numbering |
| B | Map name | Feedback |
| C | Author login | ManiaExchange |
| D | Environment | ManiaExchange |
| E | Uploaded at | ManiaExchange |
| F | UID | Feedback |
| G | MapType | ManiaExchange |
| H | YN Rating | Feedback YES/NO (`X.X/5`) |
| I | YN Votes | Feedback YES/NO (count) |
| J | 5-Star Avg | Feedback 5 STARS (`X.X/5`) |
| K | 5-Star Total | Feedback 5 STARS (count) |
| L | Notes | Manual free text only (never a vote count) |

**Columns are resolved by header name from row 1**, never by hard-coded letters
(`pipeline/sheet_columns.py` in Python, `getColumnMap()` in `PursuitMaps.gs`).
Every write is shape-checked: ratings (`X.X/5`) may only go to YN Rating /
5-Star Avg, vote counts only to YN Votes / 5-Star Total, and Notes accepts text
only. Notes is validated separately (`--action check-notes`, or
`Pursuit Maps → Check Notes column` in the sheet); leftover vote counts in Notes
are cleared by `--action repair-notes --apply` / `Pursuit Maps → Fix Notes column only`.

If rows were written by an older version before the layout change, run
`Pursuit Maps → Fix shifted YN/5-Star columns` in the sheet (after deploying the
new `PursuitMaps.gs`) or `python3 pipeline/pipeline.py --action repair --apply`.
The repair moves the shifted vote block one column left, clears vote counts from
Notes, and preserves real text notes (`no OffZone wall`).

## 📄 License

MIT — see [LICENSE](LICENSE)

## 🤝 Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md)

## 🔒 Security

See [SECURITY.md](SECURITY.md)
