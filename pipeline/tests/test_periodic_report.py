#!/usr/bin/env python3
"""Tests for pipeline/periodic_report.py.

Run with:  python3 -m unittest discover -s pipeline/tests -v
"""

import contextlib
import io
import json
import re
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

    def test_full_moon_history_is_not_truncated(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fm_history = tmp_path / "full_moon_history.json"
            maps = [{"uid": "A", "name": "Old", "stars_avg": 3.0,
                     "stars_total": 10, "yn_rating": 0.0, "yn_votes": 0}]
            with mock.patch.object(pr, "FULL_MOON_HISTORY_PATH", fm_history), \
                    mock.patch.object(pr, "DATA_DIR", tmp_path), \
                    mock.patch.object(pr, "now_utc",
                                      lambda: datetime(2026, 12, 24, tzinfo=timezone.utc)):
                self.assertEqual(pr.append_full_moon_snapshot(maps), 1)
                self.assertEqual(pr.append_full_moon_snapshot(maps), 1)  # identical skipped
                maps[0]["stars_total"] = 11
                self.assertEqual(pr.append_full_moon_snapshot(maps), 2)
            stored = json.loads(fm_history.read_text(encoding="utf-8"))["snapshots"]
            self.assertEqual(len(stored), 2)


class FullMoonTest(unittest.TestCase):
    def test_full_moon_is_the_astronomical_utc_date(self):
        dec24 = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)
        dec26 = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(pr.full_moon_datetime(2026, 12, 24).date().isoformat(),
                         "2026-12-24")
        self.assertTrue(pr.is_full_moon_day(dec24))
        self.assertFalse(pr.is_full_moon_day(dec26))

    def test_full_moon_auto_runs_only_on_full_moon_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_path = Path(tmp) / "last_run.json"
            with mock.patch.object(pr, "LAST_RUN_PATH", run_path), \
                    mock.patch.object(pr, "now_utc",
                                      lambda: datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)):
                self.assertTrue(pr.is_due("full-moon"))
                run_path.write_text(json.dumps({
                    "date": "2026-12-24", "cadence": "weekly"}), encoding="utf-8")
                self.assertTrue(pr.is_due("full-moon"))
                run_path.write_text(json.dumps({
                    "date": "2026-12-24", "cadence": "full-moon",
                    "full_moon_date": "2026-12-24"}), encoding="utf-8")
                self.assertFalse(pr.is_due("full-moon"))
            # A delayed CI run 1-2 days after the full moon still publishes once.
            run_path.write_text(json.dumps({
                "date": "2026-12-24", "cadence": "full-moon",
                "full_moon_date": "2026-12-24"}), encoding="utf-8")
            with mock.patch.object(pr, "LAST_RUN_PATH", run_path), \
                    mock.patch.object(pr, "now_utc",
                                      lambda: datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)):
                self.assertFalse(pr.is_due("full-moon"))
                run_path.write_text(json.dumps({
                    "date": "2026-11-24", "cadence": "full-moon",
                    "full_moon_date": "2026-11-24"}), encoding="utf-8")
                self.assertTrue(pr.is_due("full-moon"))
            with mock.patch.object(pr, "LAST_RUN_PATH", run_path), \
                    mock.patch.object(pr, "now_utc",
                                      lambda: datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)):
                self.assertFalse(pr.is_due("full-moon"))


class LeastPlayedTest(unittest.TestCase):
    def test_least_played_orders_by_votes_and_surfaces_hidden_gems(self):
        maps = [
            {"uid": "a", "name": "Popular", "stars_avg": 4.0, "stars_total": 50,
             "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "b", "name": "Zero Low", "stars_avg": 3.0, "stars_total": 0,
             "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "c", "name": "Zero High", "stars_avg": 4.5, "stars_total": 0,
             "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "d", "name": "Few", "stars_avg": 3.5, "stars_total": 2,
             "yn_rating": 0.0, "yn_votes": 1},
        ]
        self.assertEqual([m["name"] for m in pr.least_played(maps, n=3)],
                         ["Zero High", "Zero Low", "Few"])

    def test_vote_status_and_change_columns(self):
        self.assertEqual(pr.map_vote_status({"stars_total": 0, "yn_votes": 0}),
                         "No votes yet")
        self.assertEqual(pr.map_vote_status({"stars_avg": 1.0, "stars_total": 1}),
                         "Too few votes")
        self.assertEqual(pr.map_vote_status({"stars_avg": 2.2, "stars_total": 8,
                                             "yn_votes": 0}),
                         "Needs improvement")
        self.assertEqual(pr.map_vote_status({"stars_avg": 4.2, "stars_total": 8,
                                             "yn_votes": 0}),
                         "Good, needs plays")
        self.assertEqual(pr.map_vote_status({"stars_avg": 4.2, "stars_total": 50,
                                             "yn_votes": 0}),
                         "Well received")
        # Y/N votes and rating changes must not leak into 5-Star movement.
        self.assertEqual(pr.map_vote_status({"stars_avg": 0.0, "stars_total": 0,
                                             "yn_rating": 4.8, "yn_votes": 30}),
                         "No votes yet")
        prev = {"uid": "a", "stars_avg": 3.0, "stars_total": 10,
                "yn_rating": 2.0, "yn_votes": 10}
        cur = {"uid": "a", "stars_avg": 3.5, "stars_total": 13,
               "yn_rating": 2.0, "yn_votes": 40}
        new_votes, delta, trend = pr.vote_change(cur, prev)
        self.assertEqual(new_votes, 3)
        self.assertAlmostEqual(delta, 0.5)
        self.assertEqual(trend, "up")
        self.assertEqual(pr.change_columns(cur, {"a": prev}), ("+3", "▲ +0.50"))
        self.assertEqual(pr.change_columns(cur, {}), ("—", "—"))
        # A Y/N-only change does not produce a 5-Star trend.
        yn_only = {"uid": "a", "stars_avg": 3.0, "stars_total": 10,
                   "yn_rating": 4.5, "yn_votes": 40}
        self.assertEqual(pr.vote_change(yn_only, prev), (0, 0.0, "flat"))

    def test_attention_lists_reasons_with_notes_and_uploaded(self):
        now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
        prev = {
            "low": {"uid": "low", "stars_avg": 2.5, "stars_total": 10},
            "drop": {"uid": "drop", "stars_avg": 4.0, "stars_total": 10},
            "old": {"uid": "old", "stars_avg": 4.0, "stars_total": 0},
            "gem": {"uid": "gem", "stars_avg": 4.2, "stars_total": 10},
        }
        maps = [
            {"uid": "low", "name": "Low", "stars_avg": 2.4, "stars_total": 10,
             "uploaded": "2026-01-01 10:00:00", "notes": "fix CP"},
            {"uid": "drop", "name": "Drop", "stars_avg": 3.6, "stars_total": 12,
             "uploaded": "2026-01-01 10:00:00", "notes": ""},
            {"uid": "old", "name": "Old", "stars_avg": 4.0, "stars_total": 0,
             "uploaded": "2015-01-01 10:00:00", "notes": ""},
            {"uid": "fresh", "name": "Fresh", "stars_avg": 0.0, "stars_total": 0,
             "uploaded": "2026-12-20 10:00:00", "notes": ""},
            {"uid": "gem", "name": "Gem", "stars_avg": 4.2, "stars_total": 10,
             "uploaded": "2026-06-01 10:00:00", "notes": ""},
            {"uid": "one", "name": "One vote", "stars_avg": 1.0, "stars_total": 1,
             "uploaded": "2015-01-01 10:00:00", "notes": ""},
        ]
        rows, total, authors = pr.map_attention(maps, prev, now)
        by_name = {row[1]: row for row in rows}
        self.assertEqual(total, 6)
        self.assertTrue(authors)
        self.assertEqual(authors[0][0], "Unknown")
        self.assertEqual(authors[0][1:4], ["6", "2", "4"])
        self.assertIn("Low rating", by_name["Low"][9])
        self.assertEqual(by_name["Low"][10], "fix CP")
        self.assertIn("Rating falling", by_name["Drop"][9])
        self.assertIn("Old and ignored", by_name["Old"][9])
        self.assertIn("Fresh - collecting votes", by_name["Fresh"][9])
        self.assertIn("Hidden gem", by_name["Gem"][9])
        self.assertNotIn("Low rating", by_name["One vote"][9])


class DataWarningsTest(unittest.TestCase):
    def test_flags_rating_without_votes_and_negative_growth(self):
        maps = [
            {"uid": "a", "name": "A", "stars_avg": 3.4, "stars_total": 0},
            {"uid": "b", "name": "B", "stars_avg": 4.0, "stars_total": 10},
            {"uid": "c", "name": "C", "stars_avg": 4.0, "stars_total": 10},
        ]
        prev = {"b": {"uid": "b", "stars_total": 12},
                "c": {"uid": "c", "stars_total": 8}}
        warnings = pr.data_warnings(maps, prev)
        self.assertEqual([w[0] for w in warnings], ["A", "B"])
        self.assertIn("vote count is 0", warnings[0][1])
        self.assertIn("dropped by 2", warnings[1][1])

    def test_flags_impossible_average_and_accepts_consistent_growth(self):
        maps = [
            {"uid": "bad", "name": "Impossible", "stars_avg": 4.5, "stars_total": 11},
            {"uid": "ok", "name": "Consistent", "stars_avg": 3.5, "stars_total": 11},
            # No previous sample to compare against: positive votes, no warning.
            {"uid": "new", "name": "Fresh", "stars_avg": 4.0, "stars_total": 5},
        ]
        prev = {
            "bad": {"uid": "bad", "stars_avg": 3.4, "stars_total": 10},
            "ok": {"uid": "ok", "stars_avg": 3.4, "stars_total": 10},
        }
        warnings = pr.data_warnings(maps, prev)
        self.assertEqual([w[0] for w in warnings], ["Impossible"])
        self.assertIn("mathematically impossible", warnings[0][1])
        self.assertIn("+1.10", warnings[0][1])
        self.assertIn("only 1 new vote(s)", warnings[0][1])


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
        self.assertEqual([e["name"] for e in improved], ["A"])
        self.assertEqual([e["name"] for e in declined], ["D"])
        a = improved[0]
        self.assertAlmostEqual(a["delta"], 0.5)
        self.assertEqual((a["stars_total"], a["new_votes"]), (100, 0))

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
        self.assertIn("| 1 | Pursuit & 'Pipe \\| Map' | 50 | 3.5/5 | +10 |", report)
        self.assertIn("| 1 | old | 3.0/5→3.2/5 | +0.20 | 45 (+5) |", report)
        self.assertIn("a\\|b", report)  # pipe escaped in the distribution table
        self.assertNotIn("█", report)
        self.assertNotIn("░", report)
        self.assertIn("| 5★ Votes (new) |", report)
        # Race prefix stripped and counted consistently
        self.assertIn("Race", report)
        self.assertNotIn("TrackMania\\Race", report)
        self.assertIn("<!doctype html>", page)
        self.assertIn("Save as PDF", page)
        self.assertIn('<svg class="chart', page)
        self.assertIn("Pursuit &amp; &#x27;Pipe | Map&#x27;", page)
        # Empty Notes and YN columns are hidden; longer names are kept in Markdown.
        self.assertNotIn("Notes / Feedback", page)
        self.assertNotIn("Notes</th>", page)
        self.assertNotIn("YN</th>", page)

    def test_new_maps_survive_same_day_rerun_and_show_vote_change(self):
        fixed = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        maps = [
            {"uid": "u1", "name": "Old Map", "author": "a", "env": "Stadium",
             "maptype": "TrackMania\\Race", "uploaded": "2026-10-01 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 3.5, "stars_total": 13},
            {"uid": "u2", "name": "New Map", "author": "b", "env": "Canyon",
             "maptype": "TrackMania\\Race", "uploaded": "2026-12-10 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 4.0, "stars_total": 3},
        ]
        history = {"snapshots": [
            {"timestamp": "2026-11-20T09:00:00Z", "maps": [
                {"uid": "u1", "name": "Old Map", "yn_rating": 0.0, "yn_votes": 0,
                 "stars_avg": 3.0, "stars_total": 10}]},
            {"timestamp": "2026-12-10T09:00:00Z", "maps": [
                {"uid": "u1", "name": "Old Map", "yn_rating": 0.0, "yn_votes": 0,
                 "stars_avg": 3.1, "stars_total": 11}]},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "history.json").write_text(json.dumps(history), encoding="utf-8")
            (t / "last_report.json").write_text(json.dumps({
                "date": "2026-11-10", "uids": ["u1"]}), encoding="utf-8")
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
                first, _ = pr.build_report("monthly", do_snapshot=False)
                second, _ = pr.build_report("monthly", do_snapshot=False)
                state = json.loads((t / "last_report.json").read_text(encoding="utf-8"))
                page = (t / "latest.html").read_text(encoding="utf-8")
        for report in (first, second):
            self.assertIn("**1** map(s) added since the last periodic report", report)
            self.assertIn("New Map", report)
            self.assertIn("| +3 | ▲ +0.50 |", report)
            self.assertIn("| +3 | new |", report)
            self.assertIn("Rarely Played Maps (fewest votes)", report)
        self.assertEqual(state["date"], "2026-12-18")
        self.assertEqual(state["baseline_date"], "2026-11-10")
        self.assertIn("Rarely Played", page)
        self.assertIn("New Since Last Report", page)
        self.assertIn("+3", page)


class LunarMagazineVisualTest(unittest.TestCase):
    def test_clean_spaced_name_collapses_spelled_out_words(self):
        self.assertEqual(pr.clean_spaced_name("P l u s  b y  K i K i 1 1 3"),
                         "Plus by KiKi113")
        self.assertEqual(pr.clean_spaced_name("Pursuit - Thunderbowl"),
                         "Pursuit - Thunderbowl")
        self.assertEqual(pr.clean_spaced_name("A B  Word"), "A B  Word")
        self.assertEqual(pr.clean_spaced_name("  Pursuit &amp; &#039;X&#039;  "),
                         "Pursuit & 'X'")
        self.assertEqual(pr.clean_spaced_name(""), "")

    def test_next_full_moon_is_strictly_after_the_reference_instant(self):
        before = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.assertEqual(pr.next_full_moon(before).date().isoformat(), "2026-12-24")
        after = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)
        nxt = pr.next_full_moon(after)
        self.assertEqual(nxt.date().isoformat(), "2027-01-22")
        self.assertGreater(nxt, after)
        exact = pr.full_moon_datetime(2026, 12, 24)
        self.assertGreater(pr.next_full_moon(exact), exact)
        self.assertEqual(pr.next_full_moon(exact).date().isoformat(), "2027-01-22")

    def test_spotlight_cards_cover_leader_gem_climber_and_priority_fix(self):
        maps = [
            {"uid": "lead", "name": "Ada Lovelace", "author": "ada", "env": "Stadium",
             "stars_avg": 4.8, "stars_total": 50, "uploaded": "2025-01-01 10:00:00"},
            {"uid": "gem", "name": "P l u s  b y  K i K i 1 1 3", "author": "kiki",
             "env": "Lagoon", "stars_avg": 4.6, "stars_total": 8,
             "uploaded": "2025-01-01 10:00:00"},
            {"uid": "rise", "name": "Rising Star", "author": "rise", "env": "Canyon",
             "stars_avg": 3.5, "stars_total": 12, "uploaded": "2025-01-01 10:00:00"},
            {"uid": "fix", "name": "Broken", "author": "fix", "env": "Valley",
             "stars_avg": 2.0, "stars_total": 10, "uploaded": "2025-01-01 10:00:00"},
        ]
        prev = {"rise": {"uid": "rise", "stars_avg": 3.0, "stars_total": 8}}
        cards = pr.spotlight_cards(maps, prev)
        self.assertEqual([c["key"] for c in cards],
                         ["leader", "gem", "climber", "fix"])
        by_key = {c["key"]: c for c in cards}
        self.assertEqual(by_key["leader"]["eyebrow"], "Podium Leader")
        self.assertEqual(by_key["leader"]["metric"], "4.8/5")
        self.assertIn("50 5★ votes", by_key["leader"]["detail"])
        self.assertEqual(by_key["gem"]["eyebrow"], "Gem of the Moon")
        self.assertEqual(by_key["gem"]["name"], "Plus by KiKi113")
        self.assertEqual(by_key["gem"]["metric"], "4.6/5")
        self.assertEqual(by_key["climber"]["eyebrow"], "Fastest Climber")
        self.assertEqual(by_key["climber"]["metric"], "+0.50")
        self.assertIn("+4 votes", by_key["climber"]["detail"])
        self.assertEqual(by_key["fix"]["eyebrow"], "Top Priority Fix")
        self.assertEqual(by_key["fix"]["metric"], "2.0/5")
        self.assertEqual(by_key["fix"]["meta"], "fix · Valley")

    def test_spotlight_falls_back_to_most_active_when_no_rating_climber(self):
        maps = [
            {"uid": "busy", "name": "Busy Map", "author": "a", "env": "Stadium",
             "stars_avg": 3.0, "stars_total": 15, "uploaded": "2025-01-01 10:00:00"},
            {"uid": "bad", "name": "Bad Map", "author": "b", "env": "Canyon",
             "stars_avg": 1.5, "stars_total": 20, "uploaded": "2025-01-01 10:00:00"},
        ]
        prev = {"busy": {"uid": "busy", "stars_avg": 3.0, "stars_total": 10}}
        by_key = {c["key"]: c for c in pr.spotlight_cards(maps, prev)}
        self.assertEqual(by_key["climber"]["eyebrow"], "Most Active")
        self.assertEqual(by_key["climber"]["metric"], "+5")
        self.assertIn("new 5★ votes", by_key["climber"]["detail"])
        self.assertEqual(pr.spotlight_cards([], {}), [])

    def test_star_bar_uses_semantic_colours_and_exact_fill_width(self):
        red = pr.svg_star_bar(2.5, 40, 5)
        self.assertIn('<svg class="star-bar"', red)
        self.assertIn('width="20.0"', red)
        self.assertIn("#e11d48", red)
        self.assertIn("5★ average 2.50 out of 5", red)
        amber = pr.svg_star_bar(3.5, 40, 5)
        self.assertIn('width="28.0"', amber)
        self.assertIn("#d97706", amber)
        green = pr.svg_star_bar(4.2, 40, 5)
        self.assertIn('width="33.6"', green)
        self.assertIn("#059669", green)
        zero = pr.svg_star_bar(0, 40, 5)
        self.assertNotIn('width="0.0"', zero)
        self.assertIn("5★ average 0.00 out of 5", zero)

    def test_scatter_quadrant_has_zones_thresholds_env_dots_and_tooltips(self):
        points = [
            {"name": "A & B", "votes": 50, "avg": 4.2, "env": "Stadium"},
            {"name": "C", "votes": 3, "avg": 2.5, "env": "Canyon"},
            {"name": "D", "votes": 10, "avg": 3.5, "env": "Lagoon"},
            {"name": "Zero", "votes": 0, "avg": 0.0, "env": "Valley"},
        ]
        svg = pr.svg_scatter_quadrant(points)
        self.assertIn('<svg class="chart scatter-chart"', svg)
        for label in ("Hidden Gems", "Hall of Fame", "Unexplored", "Needs Fix", "Core Pool"):
            self.assertIn(label, svg)
        for cls in ("threshold-x5", "threshold-x20", "threshold-y30", "threshold-y38"):
            self.assertIn(cls, svg)
        self.assertEqual(svg.count("<circle"), 3)
        self.assertNotIn(">Zero<", svg)
        self.assertIn("#059669", svg)
        self.assertIn("#ea580c", svg)
        self.assertIn("#0284c7", svg)
        self.assertIn("A &amp; B · 50 votes · 4.20/5 · Stadium</title>", svg)
        self.assertIn("5★ votes (log scale)", svg)
        self.assertIn("5★ average rating", svg)

    def test_vertical_histogram_has_buckets_titles_counts_and_average_line(self):
        svg = pr.svg_vertical_hist(
            [("1.0", 0), ("3.0", 22), ("3.5", 151), ("4.0", 121), ("5.0", 3)], 3.68)
        self.assertIn('<svg class="chart hist-chart"', svg)
        self.assertIn("<title>3.5/5 · 151 map(s)</title>", svg)
        self.assertIn("<title>4.0/5 · 121 map(s)</title>", svg)
        self.assertNotIn("1.0/5 · 0", svg)
        self.assertIn('class="hist-avg-line"', svg)
        self.assertIn("avg 3.68", svg)
        self.assertEqual(pr.svg_vertical_hist([], 3.5), "")
        self.assertEqual(pr.svg_vertical_hist([("0.5", 3), ("bad", 1)], 3.5), "")

    def test_donut_chart_has_segment_titles_share_and_center_total(self):
        svg = pr.svg_donut([("Stadium", 3), ("Canyon", 1)])
        self.assertIn('<svg class="chart donut-chart"', svg)
        self.assertIn("<title>Stadium · 3 (75%)</title>", svg)
        self.assertIn("<title>Canyon · 1 (25%)</title>", svg)
        self.assertIn(">4</text>", svg)
        self.assertIn(">maps</text>", svg)
        single = pr.svg_donut([("Only", 2)], center_label="tracks")
        self.assertIn("<title>Only · 2 (100%)</title>", single)
        self.assertIn(">tracks</text>", single)
        self.assertEqual(pr.svg_donut([]), "")

    def test_diverging_bar_chart_draws_improvements_right_and_declines_left(self):
        movers = {
            "improved": [{"name": "Rising", "delta": 0.20, "new_votes": 2,
                          "stars_total": 72}],
            "declined": [{"name": "Falling", "delta": -0.70, "new_votes": 1,
                          "stars_total": 55}],
        }
        svg = pr.svg_diverging_bar(movers, {"Falling"})
        self.assertIn('<svg class="chart diverging-chart"', svg)
        self.assertIn('class="group-sep"', svg)
        self.assertIn("#059669", svg)
        self.assertIn("#e11d48", svg)
        self.assertIn(">Rising</text>", svg)
        self.assertIn(">Falling</text>", svg)
        self.assertIn("+0.20 (+2)", svg)
        self.assertIn("⚠ -0.70 (+1)", svg)
        self.assertIn("check sheet data", svg)
        self.assertEqual(pr.svg_diverging_bar({}), "")
        self.assertEqual(pr.svg_diverging_bar({"improved": [], "declined": []}), "")

    def test_moon_phase_art_is_vector_with_halo_and_craters(self):
        svg = pr.svg_moon_phase(72)
        self.assertIn('<svg width="72" height="72"', svg)
        self.assertIn('id="moonHalo"', svg)
        self.assertIn('id="moonBody"', svg)
        self.assertGreaterEqual(svg.count("<circle"), 6)

    def test_html_report_is_four_page_lunar_magazine_with_print_and_filters(self):
        fixed = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        maps = [
            {"uid": "u1", "name": "Pursuit &amp; &#039;Pipe | Map&#039;",
             "author": "a|b", "env": "Stadium", "maptype": "TrackMania\\Race",
             "uploaded": "2026-01-10 10:00:00", "notes": "fix CP 2",
             "yn_rating": 0.0, "yn_votes": 0, "stars_avg": 2.4, "stars_total": 10},
            {"uid": "u2", "name": "P l u s  b y  K i K i 1 1 3", "author": "kiki",
             "env": "Lagoon", "maptype": "TrackMania\\PursuitArena",
             "uploaded": "2026-11-01 10:00:00", "notes": "",
             "yn_rating": 0.0, "yn_votes": 0, "stars_avg": 4.3, "stars_total": 8},
            {"uid": "u3", "name": "New Map", "author": "b", "env": "Canyon",
             "maptype": "TrackMania\\GoalHuntArena", "uploaded": "2026-12-17 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 4.0, "stars_total": 3},
            {"uid": "u4", "name": "Old Map", "author": "a", "env": "Valley",
             "maptype": "TrackMania\\Race", "uploaded": "2025-01-10 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 3.3, "stars_total": 40},
        ]
        baseline = {"timestamp": "2026-11-10T09:00:00Z", "maps": [
            {"uid": "u1", "name": "u1", "stars_avg": 2.5, "stars_total": 8,
             "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "u2", "name": "u2", "stars_avg": 4.3, "stars_total": 7,
             "yn_rating": 0.0, "yn_votes": 0},
            {"uid": "u4", "name": "u4", "stars_avg": 3.6, "stars_total": 38,
             "yn_rating": 0.0, "yn_votes": 0},
        ]}
        history = {"snapshots": [
            baseline,
            {"timestamp": "2026-12-10T09:00:00Z", "maps": [
                {"uid": "u1", "name": "u1", "stars_avg": 2.5, "stars_total": 8,
                 "yn_rating": 0.0, "yn_votes": 0},
                {"uid": "u2", "name": "u2", "stars_avg": 4.3, "stars_total": 8,
                 "yn_rating": 0.0, "yn_votes": 0},
                {"uid": "u4", "name": "u4", "stars_avg": 3.3, "stars_total": 39,
                 "yn_rating": 0.0, "yn_votes": 0},
            ]},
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
                pr.build_report("monthly", do_snapshot=False)
                page = (t / "latest.html").read_text(encoding="utf-8")
                # With no notes in the data, the optional Notes column disappears.
                maps[0]["notes"] = ""
                pr.build_report("monthly", do_snapshot=False)
                page_without_notes = (t / "latest.html").read_text(encoding="utf-8")

        self.assertEqual(page.count('<section class="sheet'), 4)
        for index in range(1, 5):
            self.assertIn(f"Page {index} of 4", page)
        self.assertIn("Pursuit Maps · Monthly Report (", page)
        self.assertIn("generated 2026-12-18 12:00 UTC", page)
        self.assertIn("@page { size: A4 landscape", page)
        self.assertIn("@media print", page)
        self.assertIn("break-after: page;", page)
        self.assertIn(".sheet:last-child { break-after: auto; page-break-after: auto; }", page)
        self.assertIn(".no-print, .att-toolbar, .hero-actions { display: none !important; }", page)
        self.assertIn("next full moon <strong>2026-12-24</strong>", page)
        self.assertIn("Save as PDF", page)
        self.assertIn('id="theme-toggle"', page)
        self.assertIn("localStorage.getItem('pm-report-theme')", page)
        self.assertIn('id="att-search"', page)
        self.assertIn('id="att-filter-status"', page)

        # Cover / chapter artwork is inline SVG, including chart tooltips.
        self.assertIn('id="moonHalo"', page)
        self.assertIn('class="chart scatter-chart"', page)
        self.assertIn('class="chart hist-chart"', page)
        self.assertIn('class="chart donut-chart"', page)
        self.assertIn('class="chart diverging-chart"', page)
        self.assertIn('class="star-bar"', page)
        self.assertIn("10 votes · 2.40/5 · Stadium</title>", page)

        # Data table: notes are shown only when present; no empty YN column.
        self.assertIn("Notes</th>", page)
        self.assertIn("fix CP 2", page)
        self.assertNotIn("YN</th>", page)
        self.assertIn("attention-table", page_without_notes)
        self.assertNotIn("Notes</th>", page_without_notes)
        self.assertNotIn("YN</th>", page_without_notes)

    def test_markdown_has_data_warnings_and_no_empty_yn_notes_columns(self):
        fixed = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        maps = [
            {"uid": "u1", "name": "Ghost Rating", "author": "a", "env": "Stadium",
             "maptype": "TrackMania\\Race", "uploaded": "2026-01-10 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 3.4, "stars_total": 0},
            {"uid": "u2", "name": "Dropped Votes", "author": "b", "env": "Lagoon",
             "maptype": "TrackMania\\PursuitArena", "uploaded": "2026-02-10 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 3.5, "stars_total": 8},
        ]
        base_maps = [
            {"uid": "u2", "name": "Dropped Votes", "stars_avg": 3.5,
             "stars_total": 12, "yn_rating": 0.0, "yn_votes": 0},
        ]
        history = {"snapshots": [
            {"timestamp": "2026-11-10T09:00:00Z", "maps": base_maps},
            {"timestamp": "2026-12-10T09:00:00Z", "maps": base_maps},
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
        self.assertIn("Data Warnings", report)
        self.assertIn("vote count is 0", report)
        self.assertIn("dropped by 4", report)
        self.assertNotIn("| YN |", report)
        self.assertNotIn("Notes / Feedback |", report)
        self.assertIn("Data Integrity Warnings", page)
        self.assertIn("stored sheet values look inconsistent", page.lower())


class HistogramAlignmentTest(unittest.TestCase):
    def test_vertical_histogram_tick_and_bar_pairs_are_aligned(self):
        items = [("0.0", 0), ("0.5", 0), ("1.0", 0), ("1.5", 1), ("2.0", 2),
                 ("2.5", 5), ("3.0", 22), ("3.5", 151), ("4.0", 121),
                 ("4.5", 12), ("5.0", 3)]
        svg = pr.svg_vertical_hist(items, 3.68)
        rectangles = re.findall(
            r'<rect x="([0-9.]+)" y="[0-9.]+" width="([0-9.]+)" '
            r'height="[0-9.]+"[^>]*><title>([0-9.]+)/5 · ([0-9]+) map\(s\)</title></rect>', svg)
        bars = [(float(x) + float(w) / 2, val, int(cnt))
                for x, w, val, cnt in rectangles]
        ticks = {val: float(x) for x, val in re.findall(
            r'<text class="tick-label" x="([0-9.]+)"[^>]*>([0-9.]+)</text>', svg)}
        counts = {x: int(text) for x, text in re.findall(
            r'<text class="bar-count" x="([0-9.]+)"[^>]*>([0-9]+)</text>', svg)}
        expected = {"1.5": 1, "2.0": 2, "2.5": 5, "3.0": 22,
                    "3.5": 151, "4.0": 121, "4.5": 12, "5.0": 3}
        self.assertEqual({val: cnt for _, val, cnt in bars}, expected)
        self.assertEqual(sum(cnt for _, _, cnt in bars), 317)
        self.assertIn("1.0", ticks)
        self.assertNotIn("1.0", [val for _, val, _ in bars])
        for center, val, cnt in bars:
            self.assertAlmostEqual(center, ticks[val], delta=0.15)
            count_x = min(counts, key=lambda x: abs(float(x) - center))
            self.assertAlmostEqual(float(count_x), ticks[val], delta=0.15)
            self.assertEqual(counts[count_x], cnt)


class RarelyPlayedFilterTest(unittest.TestCase):
    def test_excludes_warnings_and_legacy_zero_vote_maps(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        maps = [
            {"uid": "warn", "name": "Broken", "stars_avg": 3.4, "stars_total": 0,
             "uploaded": "2026-12-10 10:00:00"},
            {"uid": "old0", "name": "Legacy zero", "stars_avg": 0.0, "stars_total": 0,
             "uploaded": "2018-03-01 10:00:00", "author": "aurovee"},
            {"uid": "old_votes", "name": "Old but played", "stars_avg": 4.0,
             "stars_total": 3, "uploaded": "2019-01-01 10:00:00"},
            {"uid": "fresh0", "name": "Fresh zero", "stars_avg": 0.0,
             "stars_total": 0, "uploaded": "2026-12-13 10:00:00"},
            {"uid": "nodate", "name": "Undated not found", "stars_avg": 0.0,
             "stars_total": 0, "uploaded": "", "mx_status": "not found"},
        ]
        ranked = pr.least_played(maps, n=10, warning_names={"Broken"}, now=now)
        names = [m["name"] for m in ranked]
        self.assertIn("Fresh zero", names)
        self.assertIn("Old but played", names)
        self.assertNotIn("Broken", names)
        self.assertNotIn("Legacy zero", names)
        self.assertNotIn("Undated not found", names)
        self.assertEqual(names[0], "Fresh zero")
        self.assertTrue(pr.is_archived_map(maps[1], now=now))
        self.assertFalse(pr.is_archived_map(maps[2], now=now))
        self.assertFalse(pr.is_archived_map(maps[3], now=now))

    def test_spotlight_climber_needs_ten_votes_and_skips_warnings(self):
        maps = [
            {"uid": "low", "name": "Tiny sample", "author": "a", "env": "Stadium",
             "stars_avg": 3.8, "stars_total": 8, "uploaded": "2026-01-01 10:00:00"},
            {"uid": "warn", "name": "Bad data", "author": "b", "env": "Canyon",
             "stars_avg": 4.0, "stars_total": 30, "uploaded": "2026-01-01 10:00:00"},
            {"uid": "solid", "name": "Solid Climber", "author": "c", "env": "Lagoon",
             "stars_avg": 3.6, "stars_total": 15, "uploaded": "2026-01-01 10:00:00"},
        ]
        prev = {
            "low": {"uid": "low", "stars_avg": 2.0, "stars_total": 7},
            "warn": {"uid": "warn", "stars_avg": 2.0, "stars_total": 29},
            "solid": {"uid": "solid", "stars_avg": 3.2, "stars_total": 12},
        }
        cards = pr.spotlight_cards(maps, prev, warning_names={"Bad data"})
        by_key = {c["key"]: c for c in cards}
        self.assertEqual(by_key["climber"]["name"], "Solid Climber")
        # The tiny sample (+1.80) is skipped because it has < 10 votes,
        # so the solid map (+0.40) wins instead.
        self.assertNotEqual(by_key["climber"]["name"], "Tiny sample")
        cards_no_warn = pr.spotlight_cards(maps, prev)
        by_key2 = {c["key"]: c for c in cards_no_warn}
        self.assertEqual(by_key2["climber"]["name"], "Bad data")
        # Warnings never win a spotlight slot even with a big delta.
        self.assertTrue(all(c["name"] != "Bad data" for c in cards))


class SeasonYearTest(unittest.TestCase):
    def test_period_info_maps_months_to_meteorological_seasons(self):
        self.assertEqual(pr.period_info("season", datetime(2026, 4, 15, tzinfo=timezone.utc))["key"],
                         "2026-spring")
        self.assertEqual(pr.period_info("season", datetime(2026, 7, 1, tzinfo=timezone.utc))["key"],
                         "2026-summer")
        self.assertEqual(pr.period_info("season", datetime(2026, 10, 31, tzinfo=timezone.utc))["key"],
                         "2026-autumn")
        winter = pr.period_info("season", datetime(2026, 12, 27, tzinfo=timezone.utc))
        self.assertEqual(winter["key"], "2026-winter")
        self.assertEqual(winter["label"], "Winter 2026")
        self.assertEqual(winter["start"], datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertEqual(winter["end"], datetime(2027, 3, 1, tzinfo=timezone.utc))
        jan = pr.period_info("season", datetime(2027, 1, 10, tzinfo=timezone.utc))
        self.assertEqual(jan["key"], "2026-winter")
        self.assertEqual(pr.period_info("year", datetime(2026, 12, 27, tzinfo=timezone.utc))["key"],
                         "2026")
        self.assertEqual(pr.period_info("year", datetime(2027, 1, 10, tzinfo=timezone.utc))["key"],
                         "2026")
        self.assertEqual(pr.period_info("season", datetime(2026, 12, 27, tzinfo=timezone.utc))["theme"],
                         "winter")
        self.assertEqual(pr.period_info("year", datetime(2026, 12, 27, tzinfo=timezone.utc))["theme"],
                         "year")

    def test_period_snapshots_are_not_truncated(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            period_history = t / "period_history.json"
            snaps = [{"timestamp": f"2026-01-{i % 28 + 1:02d}T00:00:{i % 60:02d}Z",
                      "maps": [{"uid": f"u{i}", "name": f"M{i}", "stars_avg": 3.0,
                                "stars_total": i, "yn_rating": 0.0, "yn_votes": 0}]}
                     for i in range(185)]
            period_history.write_text(json.dumps({"snapshots": snaps}), encoding="utf-8")
            maps = [{"uid": "new", "name": "New", "stars_avg": 4.0,
                     "stars_total": 1, "yn_rating": 0.0, "yn_votes": 0}]
            with mock.patch.object(pr, "PERIOD_HISTORY_PATH", period_history), \
                    mock.patch.object(pr, "DATA_DIR", t):
                count = pr.append_period_snapshot(maps)
            self.assertEqual(count, 186)
            stored = json.loads(period_history.read_text(encoding="utf-8"))["snapshots"]
            self.assertEqual(len(stored), 186)

    def test_season_report_writes_period_paths_theme_and_creators(self):
        fixed = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        maps = [
            {"uid": "old", "name": "Old Reliable", "author": "vet", "env": "Stadium",
             "maptype": "TrackMania\\Race", "uploaded": "2025-01-01 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 4.2, "stars_total": 50},
            {"uid": "new1", "name": "Winter Wonder", "author": "frost", "env": "Lagoon",
             "maptype": "TrackMania\\PursuitArena", "uploaded": "2026-12-10 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 4.4, "stars_total": 6},
            {"uid": "new2", "name": "Snow Drift", "author": "frost", "env": "Canyon",
             "maptype": "TrackMania\\Race", "uploaded": "2026-12-18 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 2.2, "stars_total": 7},
            {"uid": "legacy", "name": "Old Archived Map", "author": "aurovee",
             "env": "Valley", "maptype": "TrackMania\\Race",
             "uploaded": "2018-03-01 10:00:00", "notes": "",
             "yn_rating": 0.0, "yn_votes": 0, "stars_avg": 0.0, "stars_total": 0},
        ]
        history = {"snapshots": [
            {"timestamp": "2026-11-20T09:00:00Z", "maps": [
                {"uid": "old", "name": "Old Reliable", "stars_avg": 4.0,
                 "stars_total": 40, "yn_rating": 0.0, "yn_votes": 0}]},
            {"timestamp": "2026-12-20T09:00:00Z", "maps": [
                {"uid": "old", "name": "Old Reliable", "stars_avg": 4.2,
                 "stars_total": 50, "yn_rating": 0.0, "yn_votes": 0}]},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "history.json").write_text(json.dumps(history), encoding="utf-8")
            def fake_pdf(html_path, pdf_path):
                Path(pdf_path).write_bytes(b"%PDF-1.4")
                return True
            with mock.patch.multiple(
                pr,
                DATA_DIR=t,
                HISTORY_PATH=t / "history.json",
                FULL_MOON_HISTORY_PATH=t / "full_moon.json",
                PERIOD_HISTORY_PATH=t / "period.json",
                REPORTS_DIR=t / "reports" / "periodic",
                SEASONAL_DIR=t / "reports" / "seasonal",
                LATEST_PATH=t / "latest.md",
                LATEST_SEASONAL_PATH=t / "latest_seasonal.md",
                LAST_RUN_PATH=t / "last_run.json",
                LAST_REPORT_PATH=t / "last_report.json",
                CURATED=t / "feedback.json",
                now_utc=lambda: fixed,
                fetch_sheet_maps=lambda: maps,
                export_pdf=fake_pdf,
            ):
                report, path = pr.build_report("season", do_snapshot=False, do_pdf=True)
                page = (t / "reports" / "seasonal" / "2026-winter.html").read_text(encoding="utf-8")
                latest = (t / "latest_seasonal.md").read_text(encoding="utf-8")
                seasonal_pdf = (t / "reports" / "seasonal" / "2026-winter.pdf").exists()
                latest_pdf = (t / "latest_seasonal.pdf").exists()
                state = json.loads((t / "last_run.json").read_text(encoding="utf-8"))
                self.assertFalse((t / "last_report.json").exists())
        self.assertEqual(path.name, "2026-winter.md")
        self.assertEqual(report, latest)
        self.assertTrue(seasonal_pdf and latest_pdf)
        self.assertEqual(state["runs"]["season"]["period"], "2026-winter")
        self.assertIn("# ❄️ Winter 2026 Report", report)
        self.assertIn("New This Winter", report)
        self.assertIn("2** map(s) added this season", report)
        self.assertIn("Archived / legacy maps excluded", report)
        self.assertIn("This Season&#x27;s Highlights", page)
        self.assertIn("Top creators this season", page)
        self.assertIn("frost", page)
        self.assertIn('data-period="winter"', page)
        self.assertIn("--indigo: #0284c7", page)
        self.assertIn("New This Winter", page)
        self.assertIn("1 map</span>", page)
        self.assertNotIn("1 maps", page)
        self.assertNotIn("new ratin", page)
        self.assertIn("Hidden Gems", page)
        self.assertEqual(page.count("Hidden Gems"), 1)

    def test_year_report_uses_oldest_snapshot_and_labels_fallback(self):
        fixed = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        maps = [
            {"uid": "old", "name": "Old Reliable", "author": "vet", "env": "Stadium",
             "maptype": "TrackMania\\Race", "uploaded": "2025-01-01 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 4.2, "stars_total": 50},
            {"uid": "new1", "name": "Year Wonder", "author": "frost", "env": "Lagoon",
             "maptype": "TrackMania\\Race", "uploaded": "2026-06-10 10:00:00",
             "notes": "", "yn_rating": 0.0, "yn_votes": 0,
             "stars_avg": 4.0, "stars_total": 6},
        ]
        history = {"snapshots": [
            {"timestamp": "2026-10-02T10:48:00Z", "maps": [
                {"uid": "old", "name": "Old Reliable", "stars_avg": 4.0,
                 "stars_total": 40, "yn_rating": 0.0, "yn_votes": 0}]},
            {"timestamp": "2026-12-20T09:00:00Z", "maps": [
                {"uid": "old", "name": "Old Reliable", "stars_avg": 4.2,
                 "stars_total": 50, "yn_rating": 0.0, "yn_votes": 0}]},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "history.json").write_text(json.dumps(history), encoding="utf-8")
            with mock.patch.multiple(
                pr,
                DATA_DIR=t,
                HISTORY_PATH=t / "history.json",
                FULL_MOON_HISTORY_PATH=t / "full_moon.json",
                PERIOD_HISTORY_PATH=t / "period.json",
                REPORTS_DIR=t / "reports" / "periodic",
                YEARLY_DIR=t / "reports" / "yearly",
                LATEST_PATH=t / "latest.md",
                LATEST_YEARLY_PATH=t / "latest_yearly.md",
                LAST_RUN_PATH=t / "last_run.json",
                LAST_REPORT_PATH=t / "last_report.json",
                CURATED=t / "feedback.json",
                now_utc=lambda: fixed,
                fetch_sheet_maps=lambda: maps,
            ):
                report, path = pr.build_report("year", do_snapshot=False)
                page = (t / "reports" / "yearly" / "2026.html").read_text(encoding="utf-8")
                latest = (t / "latest_yearly.md").read_text(encoding="utf-8")
        self.assertEqual(path.name, "2026.md")
        self.assertEqual(report, latest)
        self.assertIn("# 🏆 2026 Year in Review", report)
        self.assertIn("Vote history does not reach the start of 2026 Year in Review", report)
        self.assertIn("oldest available snapshot (2026-10-02T10:48:00Z)", report)
        self.assertIn('data-period="year"', page)
        self.assertIn("--indigo: #a16207", page)
        self.assertIn("2026 Year in Review", page)
        self.assertIn("New This Year", page)

    def test_season_and_year_due_checks_use_run_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_path = Path(tmp) / "last_run.json"
            now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
            with mock.patch.object(pr, "LAST_RUN_PATH", run_path), \
                    mock.patch.object(pr, "now_utc", lambda: now):
                self.assertTrue(pr.is_due("season"))
                self.assertTrue(pr.is_due("year"))
                run_path.write_text(json.dumps({"runs": {
                    "full-moon": {"period": "2026-winter", "ts": now.timestamp()},
                    "season": {"period": "2026-winter", "ts": now.timestamp()},
                    "year": {"period": "2026", "ts": now.timestamp()},
                }}), encoding="utf-8")
                self.assertFalse(pr.is_due("season"))
                self.assertFalse(pr.is_due("year"))
            spring = datetime(2027, 3, 1, 6, 0, tzinfo=timezone.utc)
            with mock.patch.object(pr, "LAST_RUN_PATH", run_path), \
                    mock.patch.object(pr, "now_utc", lambda: spring):
                self.assertTrue(pr.is_due("season"))
                self.assertFalse(pr.is_due("year"))  # yearly only opens in Dec/Jan
            jan = datetime(2027, 1, 10, 6, 0, tzinfo=timezone.utc)
            with mock.patch.object(pr, "LAST_RUN_PATH", run_path), \
                    mock.patch.object(pr, "now_utc", lambda: jan):
                self.assertFalse(pr.is_due("year"))  # same 2026 period already done


if __name__ == "__main__":
    unittest.main()
