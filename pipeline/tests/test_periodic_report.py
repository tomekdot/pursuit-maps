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
        self.assertIn('class="bar-fill"', page)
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
        self.assertIn("Rarely Played Maps (fewest votes)", page)
        self.assertIn("New 5★", page)


if __name__ == "__main__":
    unittest.main()
