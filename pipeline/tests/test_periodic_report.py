#!/usr/bin/env python3
"""Tests for pipeline/periodic_report.py.

Run with:  python3 -m unittest discover -s pipeline/tests -v
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

PIPELINE_DIR = Path(__file__).resolve().parents[1]
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import periodic_report as pr  # noqa: E402


def cell(value):
    return None if value is None else {"v": value}


def gviz_response(labels, rows):
    return "google.visualization.Query.setResponse(" + json.dumps({
        "table": {
            "cols": [{"id": chr(65 + i), "label": lbl, "type": "string"}
                     for i, lbl in enumerate(labels)],
            "rows": [{"c": [cell(v) for v in row]} for row in rows],
        }
    }) + ");"


def map_row(uid, name, yn_rating="0.0/5", yn_votes=0, stars_avg="3.0/5",
            stars_total=0, notes="", author="auth", env="Stadium", maptype="Trackmania\\Race"):
    return [1, name, author, env, "Date(2016,0,24,18,26,12)", uid, maptype,
            yn_rating, yn_votes, stars_avg, stars_total, notes]


class TextHelpersTest(unittest.TestCase):
    def test_clean_text_decodes_entities_and_strips(self):
        self.assertEqual(pr.clean_text("  Pursuit &amp; &#039;x&#039; &quot;y&quot;  "),
                         "Pursuit & 'x' \"y\"")
        self.assertEqual(pr.clean_text(42), 42)

    def test_md_cell_unescapes_pipes_and_truncates(self):
        self.assertEqual(pr.md_cell("A | B &#039;C&#039;"), "A \\| B 'C'")
        value = pr.md_cell("x" * 60, max_len=10)
        self.assertEqual(value, "x" * 10)
        # a pipe outside the kept prefix must not become a dangling escape
        value = pr.md_cell("x" * 10 + " | tail", max_len=10)
        self.assertEqual(value, "x" * 10)

    def test_distribution_markdown_uses_clean_table_not_block_bars(self):
        lines = pr.md_distribution("🌍 Maps by Environment", "Environment",
                                   [("Stadium", 5), ("Canyon", 3)])
        text = "\n".join(lines)
        self.assertIn("| Environment | Maps | Share |", text)
        self.assertIn("| Stadium | 5 | 63% |", text)
        self.assertIn("| Canyon | 3 | 38% |", text)
        self.assertNotIn("█", text)
        self.assertNotIn("░", text)


class SheetFetchTest(unittest.TestCase):
    def test_header_columns_are_authoritative_and_entities_decoded(self):
        labels = ["#", "Map name", "Author login", "Environment", "Uploaded at",
                  "UID", "MapType", "YN Rating", "YN Votes", "5-Star Avg",
                  "5-Star Total", "Notes", ""]
        rows = [
            map_row("uid1", "PC-05-Train Sim World but it&#039;s Trackman",
                    "2.5/5", 10, "4.0/5", 20, "line | with &#039;quote&#039;",
                    author="a &amp; b", maptype="TrackMania\\Race"),
            # One rating column empty: header mapping must keep fields separate.
            map_row("uid2", "Pursuit - Southern Mountains",
                    None, None, "3.2/5", 5, "no OffZone wall"),
        ]
        with mock.patch.object(pr, "http_get", return_value=gviz_response(labels, rows)):
            maps = pr.fetch_sheet_maps()
        self.assertEqual(len(maps), 2)
        first, second = maps
        self.assertEqual(first["name"], "PC-05-Train Sim World but it's Trackman")
        self.assertEqual(first["author"], "a & b")
        self.assertEqual(first["notes"], "line | with 'quote'")
        self.assertEqual((first["yn_rating"], first["yn_votes"],
                          first["stars_avg"], first["stars_total"]),
                         (2.5, 10, 4.0, 20))
        self.assertEqual(first["uploaded"], "2016-01-24 18:26:12")
        self.assertEqual(second["yn_rating"], 0.0)
        self.assertEqual(second["stars_avg"], 3.2)
        self.assertEqual(second["stars_total"], 5)
        self.assertEqual(second["notes"], "no OffZone wall")

    def test_headerless_fallback_warns_on_single_rating(self):
        labels = [""] * 12
        row = map_row("uid1", "Pursuit - One rating", "3.4/5", 8, None, None, "note")
        stderr = io.StringIO()
        with mock.patch.object(pr, "http_get", return_value=gviz_response(labels, [row])), \
                contextlib.redirect_stderr(stderr):
            maps = pr.fetch_sheet_maps()
        self.assertEqual(len(maps), 1)
        self.assertIn("WARNING:", stderr.getvalue())
        self.assertIn("row 2 (uid1)", stderr.getvalue())
        self.assertIn("exactly one rating", stderr.getvalue())


class SnapshotHistoryTest(unittest.TestCase):
    def test_parse_and_find_baseline_handles_both_timestamp_formats(self):
        snaps = [
            {"timestamp": "2026-12-01 09:00 UTC", "maps": []},
            {"timestamp": "2026-12-11T12:00:00Z", "maps": []},
            {"timestamp": "2026-12-18T10:00:00Z", "maps": []},
        ]
        self.assertEqual(
            pr.find_baseline_snapshot(snaps, datetime(2026, 12, 11, 10, tzinfo=timezone.utc))["timestamp"],
            "2026-12-01 09:00 UTC")
        self.assertEqual(
            pr.find_baseline_snapshot(snaps, datetime(2026, 12, 12, 10, tzinfo=timezone.utc))["timestamp"],
            "2026-12-11T12:00:00Z")
        # Nothing old enough: fall back to the oldest snapshot.
        self.assertEqual(
            pr.find_baseline_snapshot(snaps, datetime(2026, 11, 1, tzinfo=timezone.utc))["timestamp"],
            "2026-12-01 09:00 UTC")
        self.assertIsNone(pr.find_baseline_snapshot([], datetime.now(timezone.utc)))

    def test_append_snapshot_records_replaced_map_with_same_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            history = tmp_path / "vote_history.json"
            history.write_text(json.dumps({"snapshots": [{
                "timestamp": "2026-12-17T00:00:00Z",
                "maps": [{"uid": "A", "name": "Old", "stars_avg": 3.0,
                          "stars_total": 10, "yn_rating": 0.0, "yn_votes": 0}],
            }]}), encoding="utf-8")
            maps = [{"uid": "B", "name": "New", "stars_avg": 3.0,
                     "stars_total": 10, "yn_rating": 0.0, "yn_votes": 0}]
            with mock.patch.object(pr, "HISTORY_PATH", history), \
                    mock.patch.object(pr, "DATA_DIR", tmp_path):
                count = pr.append_snapshot(maps)
                self.assertEqual(count, 2)
                again = pr.append_snapshot(maps)
                self.assertEqual(again, 2)  # identical run not appended again
            stored = json.loads(history.read_text(encoding="utf-8"))["snapshots"]
            self.assertEqual(len(stored), 2)
            self.assertEqual(stored[-1]["maps"][0]["uid"], "B")


class TrendTest(unittest.TestCase):
    def test_zero_baseline_and_low_vote_samples_are_ignored(self):
        first = {"timestamp": "2026-12-01T00:00:00Z", "maps": [
            {"uid": "a", "name": "A", "stars_avg": 2.0, "stars_total": 100, "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "b", "name": "B", "stars_avg": 0.0, "stars_total": 0, "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "c", "name": "C", "stars_avg": 2.0, "stars_total": 2, "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "d", "name": "D", "stars_avg": 3.0, "stars_total": 20, "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "e", "name": "E", "stars_avg": 3.0, "stars_total": 100, "yn_rating": 2.0, "yn_votes": 5},
            {"uid": "f", "name": "F", "stars_avg": 3.0, "stars_total": 100, "yn_rating": 0.0, "yn_votes": 0},
        ]}
        last = {"timestamp": "2026-12-15T00:00:00Z", "maps": [
            {"uid": "a", "name": "A", "stars_avg": 2.5, "stars_total": 100, "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "b", "name": "B", "stars_avg": 4.0, "stars_total": 80, "yn_rating": 3.0, "yn_votes": 50},
            {"uid": "c", "name": "C", "stars_avg": 4.0, "stars_total": 3, "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "d", "name": "D", "stars_avg": 2.0, "stars_total": 20, "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "e", "name": "E", "stars_avg": 3.0, "stars_total": 100, "yn_rating": 4.0, "yn_votes": 15},
            {"uid": "f", "name": "F", "stars_avg": 3.0, "stars_total": 100, "yn_rating": 3.0, "yn_votes": 2},
        ]}
        improved, declined = pr.trend_movers([first, last], min_votes=10)
        self.assertEqual([e["name"] for e in improved], ["E", "A"])
        self.assertEqual([e["name"] for e in declined], ["D"])
        a = improved[1]
        self.assertAlmostEqual(a["delta"], 0.5)
        self.assertEqual((a["stars_total"], a["yn_votes"]), (100, 0))
        e = improved[0]
        self.assertAlmostEqual(e["delta"], 1.0)
        self.assertEqual((e["stars_total"], e["yn_votes"]), (100, 15))

    def test_map_types_merge_case_variant_prefix(self):
        maps = [
            {"maptype": "Trackmania\\Race"},
            {"maptype": "TrackMania\\Race"},
            {"maptype": "TrackMania\\PursuitArena"},
            {"maptype": ""},
        ]
        self.assertEqual(pr.map_type_counts(maps), {
            "Race": 2, "PursuitArena": 1, "Unknown": 1,
        })


class BuildReportTest(unittest.TestCase):
    def test_monthly_report_uses_month_baseline_and_cleans_markdown(self):
        fixed = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        maps = [{
            "uid": "u1", "name": "Pursuit &amp; &#039;Pipe | Map&#039;",
            "author": "a|b", "env": "Stadium", "maptype": "TrackMania\\Race",
            "notes": "", "yn_rating": 0.0, "yn_votes": 0,
            "stars_avg": 3.5, "stars_total": 50,
        }]
        history = {"snapshots": [
            {"timestamp": "2026-11-10T09:00:00Z", "maps": [
                {"uid": "u1", "name": "old", "yn_rating": 0.0, "yn_votes": 0,
                 "stars_avg": 3.0, "stars_total": 40}]},
            {"timestamp": "2026-12-10T09:00:00Z", "maps": [
                {"uid": "u1", "name": "old", "yn_rating": 0.0, "yn_votes": 0,
                 "stars_avg": 3.2, "stars_total": 45}]},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "history.json").write_text(json.dumps(history), encoding="utf-8")
            with mock.patch.multiple(
                pr,
                DATA_DIR=t,
                HISTORY_PATH=t / "history.json",
                REPORTS_DIR=t / "reports",
                LATEST_PATH=t / "latest.md",
                LAST_RUN_PATH=t / "last_run.json",
                LAST_REPORT_PATH=t / "last_report.json",
                CURATED=t / "feedback.json",
                now_utc=lambda: fixed,
                fetch_sheet_maps=lambda: maps,
            ):
                report, _ = pr.build_report("monthly", do_snapshot=False)
                page = (t / "latest.html").read_text(encoding="utf-8")

        self.assertIn("~monthly", report)
        self.assertNotIn("~weekly", report)
        self.assertIn("baseline: 2026-11-10T09:00:00Z", report)
        self.assertIn("| 1 | Pursuit & 'Pipe \\| Map' | 50 | 0 | +10 |", report)
        self.assertIn("a\\|b", report)  # pipe escaped in the distribution table
        self.assertNotIn("█", report)
        self.assertNotIn("░", report)
        self.assertIn("| Votes (5★ / YN) |", report)
        # Race prefix stripped and counted consistently
        self.assertIn("Race", report)
        self.assertNotIn("TrackMania\\Race", report)
        self.assertIn("<!doctype html>", page)
        self.assertIn("Save as PDF", page)
        self.assertIn('class="bar-fill"', page)
        self.assertIn("Pursuit &amp; &#x27;Pipe | Map&#x27;", page)


if __name__ == "__main__":
    unittest.main()
