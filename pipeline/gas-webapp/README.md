# GAS Web App — Deploy Once, Run Forever

This script is deployed **inside** your Google Sheet via Extensions → Apps Script.
It acts as a webhook: the Python pipeline sends HTTP POST requests with JSON data,
and this script writes to the Sheet on your behalf.

## Setup (one-time, ~2 minutes)

1. Open your Sheet:
   https://docs.google.com/spreadsheets/d/1PwcF1PXHnYhyE23-VPqHewkD_lcNMPIg7LXDN_NaVHQ/edit#gid=763170857

2. Go to **Extensions → Apps Script**

3. Delete everything in the editor, paste the contents of `PursuitMaps.gs`

4. Save (Ctrl+S), name the project "Pursuit Maps Sync"

5. Click **Deploy → New deployment**
   - Click the gear icon → **Web app**
   - Description: `Pursuit Maps Sync`
   - Execute as: **Me**
   - Who has access: **Anyone**
   - Click **Deploy**
   - If "unverified app" warning appears: Advanced → Go to Pursuit Maps Sync → Allow

6. Copy the **Web app URL** from the deployment dialog

7. Save the URL as one of:
   - Local: `pipeline/gas_url.txt` (in the repo root)
   - GitHub: Secret `GAS_WEBAPP_URL` (Settings → Secrets → Actions)

## Test

```bash
python3 pipeline/pipeline.py --action validate
```

## How It Works

The GAS script resolves every column from the row 1 headers
(`getColumnMap()`): missing headers fall back to the canonical layout
H=YN Rating, I=YN Votes, J=5-Star Avg, K=5-Star Total, L=Notes and are reported
in `missing`. Every value is shape-checked before it is written (ratings are
`X.X/5`, counts are integers, Notes is free text). The script exposes these
actions via `doPost()`:

- **sync** — receives `{"action": "sync", "maps": [...], "existing": {...}}`
  - Adds new rows into columns A-G; writes `notes` only into the header-resolved Notes column
  - Fills empty cells in existing rows using header-resolved positions

- **votes** — receives `{"action": "votes", "votes": {"UID": {...}}, "uid_to_row": {}, "dry_run": false}`
  - Updates YN Rating / YN Votes / 5-Star Avg / 5-Star Total in the columns their headers point at
  - Rejects a whole row (nothing written) if a rating would land in a count column or vice versa
  - `dry_run: true` reports the change count without writing

- **fix_columns** (alias **repair_votes**) — repairs rows shifted one column right
  by the old fixed-index writer: moves the vote block into H..K, moves/keeps real
  text notes in L (including old notes that sat in H), clears leftover vote counts
  from Notes, leaves unrecognised rows untouched and reports them. `dry_run: true`
  only previews.

- **check_columns** / **check_notes** — read-only validation reports for the vote
  block and for the Notes column separately

- **fix_notes** — clears leftover vote counts from the Notes column only; leaves
  rating-shaped values for human review and never touches text notes or votes

- **setup** — receives `{"action": "setup"}`
  - Adds any missing headers (H=YN Rating .. L=Notes) without duplicating existing ones

Sheet menu `Pursuit Maps`: Setup headers · Fix shifted YN/5-Star columns ·
Check vote columns · Check Notes column · Fix Notes column only · Sort by Uploaded At.

Tests: `node pipeline/gas-webapp/test_pursuit_maps.js` runs this script against a
fake SpreadsheetApp; `python3 -m unittest discover -s pipeline/tests` covers the
Python side.
