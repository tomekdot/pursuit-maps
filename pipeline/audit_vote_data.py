#!/usr/bin/env python3
"""Read-only sheet and vote history audit. Never writes to Google Sheets."""

import argparse
import html
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import periodic_report as report
import sheet_columns

TARGETS = (
    "Goal Hunt - Lagoon A08!", "Goal Hunt - Bullet", "UpsideDown",
    "Goal Hunt - 1 block", "Pursuit - actual one block map",
    "GHC2! #20 Magnet Chaos", "Abandoned Playground", "Interstate Valley 2",
    "Flaris by KiKi113",
)


def name_key(value):
    return re.sub(r"\s+", "", html.unescape(str(value or ""))).casefold()


def targeted(name):
    return any(name_key(t) in name_key(name) for t in TARGETS)


def raw_cell(cells, index):
    cell = cells[index] if index < len(cells) else None
    return {"v": (cell or {}).get("v"), "f": (cell or {}).get("f")}


def audit(table, snapshots, feedback=None):
    labels = [c.get("label", "") for c in table.get("cols", [])]
    columns = sheet_columns.resolve_columns(labels, strict=True)
    rows = []
    by_uid, by_name = defaultdict(list), defaultdict(list)
    invalid = []
    for number, row in enumerate(table.get("rows", []), 2):
        cells = row.get("c", [])
        raw = {field: raw_cell(cells, col) for field, col in columns.items()}
        uid = str(raw["uid"]["v"] or "").strip()
        name = str(raw["name"]["v"] or "").strip()
        if not uid and not name:
            continue
        record = {"row": number, "uid": uid, "name": name, "raw": raw}
        rows.append(record)
        if uid:
            by_uid[uid].append(record)
        by_name[name_key(name)].append(record)
        for field in ("stars_avg", "stars_total"):
            parser = report._parse_rating if field == "stars_avg" else report._parse_count
            try:
                parser(raw[field]["v"], f"row {number} {field}", strict=True)
            except ValueError as exc:
                invalid.append({"row": number, "uid": uid, "field": field,
                                "cell": raw[field], "error": str(exc)})

    duplicates = {uid: rs for uid, rs in by_uid.items() if len(rs) > 1}
    same_names = {name: rs for name, rs in by_name.items()
                  if name and len({r["uid"] for r in rs if r["uid"]}) > 1}
    feedback = feedback or []
    feedback_by_name = defaultdict(list)
    for m in feedback:
        feedback_by_name[name_key(m.get("name"))].append(m)
    feedback_comparison = []
    for r in rows:
        candidates = feedback_by_name.get(name_key(r["name"]), [])
        if targeted(r["name"]) or (candidates and r["uid"] not in {m.get("uid") for m in candidates}):
            feedback_comparison.append({"row": r["row"], "name": r["name"], "sheet_uid": r["uid"],
                                        "feedback_candidates": candidates})
    selected = [r for r in rows if targeted(r["name"]) or r["uid"] in duplicates]
    target_uids = {r["uid"] for r in selected if targeted(r["name"]) and r["uid"]}
    target_uids.update(m["uid"] for snap in snapshots for m in snap.get("maps", [])
                       if m.get("uid") and targeted(m.get("name")))
    histories, history_duplicates = defaultdict(list), []
    previous = {}
    for snap in sorted(snapshots, key=lambda s: (
            report.parse_snapshot_ts(s.get("timestamp")) or
            report.datetime.min.replace(tzinfo=report.timezone.utc))):
        grouped = defaultdict(list)
        for m in snap.get("maps", []):
            uid = m.get("uid", "")
            if uid:
                grouped[uid].append(m)
            if targeted(m.get("name")) and uid:
                target_uids.add(uid)
        for uid, entries in grouped.items():
            if len(entries) > 1:
                history_duplicates.append({"timestamp": snap.get("timestamp"),
                                           "uid": uid, "entries": entries})
            if uid not in target_uids or len(entries) != 1:
                continue
            m = entries[0]
            values = tuple(m.get(k) for k in ("stars_avg", "stars_total", "yn_rating", "yn_votes"))
            if previous.get(uid) != values:
                histories[uid].append({"timestamp": snap.get("timestamp"), **m})
                previous[uid] = values
    return {"sheet_rows": len(rows), "duplicate_uids": duplicates,
            "same_name_different_uids": same_names, "invalid_star_cells": invalid,
            "feedback_comparison": feedback_comparison,
            "selected_raw_rows": selected, "history_duplicate_uids": history_duplicates,
            "target_history_changes": dict(histories)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=report.BASE_DIR / "reports" / "vote_data_audit.json")
    parser.add_argument("--feedback-live", action="store_true",
                        help="also read current ManiaPlanet Feedback without changing the cache")
    args = parser.parse_args()
    raw = report.http_get(report.SHEET_API)
    if not raw:
        sys.exit("Cannot read live sheet; no audit written")
    table = json.loads(raw.split("(", 1)[1].rsplit(");", 1)[0])["table"]
    with open(report.HISTORY_PATH, encoding="utf-8") as f:
        snapshots = json.load(f).get("snapshots", [])
    if args.feedback_live:
        import pipeline as client
        page = client.http_get(client.FEEDBACK_URL, raise_errors=True)
        if not page:
            sys.exit("Cannot read live Feedback; no audit written")
        feedback = client.parse_feedback(page)
        if not feedback:
            sys.exit("No Feedback maps parsed; no audit written")
    else:
        with open(report.CURATED, encoding="utf-8") as f:
            feedback = json.load(f)
    result = audit(table, snapshots, feedback)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(json.dumps({k: len(v) for k, v in result.items() if isinstance(v, (list, dict))}))
    print(f"Audit saved to {args.output}")


if __name__ == "__main__":
    main()
