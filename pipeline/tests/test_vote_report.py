#!/usr/bin/env python3
"""Tests for pipeline/vote_report.py.

Run with:  python3 -m unittest discover -s pipeline/tests -v
"""

import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

PIPELINE_DIR = Path(__file__).resolve().parents[1]
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import vote_report as vr  # noqa: E402

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)


def hmap(uid, name, avg, total, yn_rating=0.0, yn_votes=0):
    return {
        "uid": uid, "name": name,
        "stars_avg": avg, "stars_total": total,
        "yn_rating": yn_rating, "yn_votes": yn_votes,
    }


def cmap(uid, name, avg, total, author="", env="Stadium",
         yn_rating=0.0, yn_votes=0):
    return {
        "uid": uid, "name": name, "author": author, "env": env,
        "stars_avg": avg, "stars_total": total,
        "yn_rating": yn_rating, "yn_votes": yn_votes,
    }


def snapshot(ts, maps):
    return {"timestamp": ts, "maps": maps}


class SparklineTest(unittest.TestCase):
    def test_rising_and_falling_sparklines(self):
        up = vr.sparkline([1.0, 2.0, 3.0, 4.0])
        down = vr.sparkline([4.0, 3.0, 2.0, 1.0])
        self.assertEqual(len(up), 4)
        self.assertLess(up[0], up[-1])
        self.assertEqual(down, up[::-1])
        self.assertLess(down[-1], down[0])

    def test_flat_single_and_empty_sparklines(self):
        flat = vr.sparkline([3.4, 3.4, 3.4, 3.4])
        self.assertEqual(flat, "▄▄▄▄")
        self.assertEqual(set(flat), {"▄"})
        self.assertEqual(vr.sparkline([3.4]), "▄")
        self.assertEqual(vr.sparkline([]), "—")
        self.assertEqual(vr.sparkline(None), "—")

    def test_long_single_letter_series_is_downsampled(self):
        spark = vr.sparkline(list(range(90)), max_len=14)
        self.assertEqual(len(spark), 14)


class TextAndThresholdTest(unittest.TestCase):
    def test_entities_and_spaced_names_are_cleaned(self):
        self.assertEqual(
            vr.clean_map_name("Pursuit - The Mall&#039;&#039;&#039;&#039;"),
            "Pursuit - The Mall''''")
        self.assertEqual(
            vr.clean_map_name("F l a r i s  b y  K i K i 1 1 3"),
            "Flaris by KiKi113")
        self.assertEqual(
            vr.md_cell("A &#039;B&#039; | C"),
            "A 'B' \\| C")

    def test_top10_uses_min_votes_threshold(self):
        current = [cmap("low", "One vote wonder", 5.0, 1, "a", "Stadium")]
        for i in range(12):
            current.append(cmap(f"u{i}", f"Map {i:02d}", 4.0 + i * 0.05, 20 + i,
                                "author", "Stadium"))
        model = vr.build_model([], current, now=NOW)
        self.assertEqual(len(model["top10"]), 10)
        names = [row["name"] for row in model["top10"]]
        self.assertNotIn("One vote wonder", names)
        self.assertTrue(all(row["votes"] >= vr.MIN_VOTES
                            for row in model["top10"]))
        self.assertEqual(sum(1 for m in model["maps"]
                             if m["name"] == "One vote wonder"), 1)
        self.assertEqual(model["top10"][0]["name"], "Map 11")
        md = vr.render_markdown(model)
        self.assertNotIn("YN Rating", md)
        self.assertNotIn("N/A", md)
        self.assertIn(f"min. {vr.MIN_VOTES} votes", md)


class TrendClassificationTest(unittest.TestCase):
    def setUp(self):
        hist = [
            snapshot("2026-12-26 11:22 UTC", [
                hmap("rise", "Rising Map", 4.0, 10, 1.0, 10),
                hmap("fall", "Falling Map", 4.0, 10),
                hmap("flat", "Flat Map", 3.0, 10, 1.0, 10),
                hmap("few", "Few Votes Map", 4.0, 3),
                hmap("zero", "Zero Votes Map", 3.4, 54),
                hmap("imp", "Impossible Map", 4.2, 12),
                hmap("drop", "Dropped Votes Map", 3.4, 54),
            ]),
        ]
        current = [
            # YN changes hugely but 5★ is flat -> must be flat.
            cmap("flat", "Flat Map", 3.0, 10, "a", "Stadium", 4.9, 99),
            cmap("rise", "Rising Map", 4.5, 10, "b", "Stadium", 0.0, 0),
            cmap("fall", "Falling Map", 3.0, 10, "c", "Stadium"),
            cmap("few", "Few Votes Map", 4.0, 3, "d", "Stadium"),
            cmap("zero", "Zero Votes Map", 3.4, 0, "e", "Stadium"),
            cmap("imp", "Impossible Map", 3.5, 13, "f", "Stadium"),
            cmap("drop", "Dropped Votes Map", 3.4, 20, "g", "Stadium"),
            cmap("new", "Brand New Map", 5.0, 1, "h", "Lagoon"),
        ]
        self.model = vr.build_model(hist, current, now=NOW)
        self.by_uid = {m["uid"]: m for m in self.model["maps"]}

    def test_categories_use_five_star_only(self):
        self.assertEqual(self.by_uid["rise"]["category"], "rising")
        self.assertEqual(self.by_uid["rise"]["delta"], 0.5)
        self.assertEqual(self.by_uid["rise"]["new_votes"], 0)
        self.assertEqual(self.by_uid["fall"]["category"], "falling")
        self.assertEqual(self.by_uid["fall"]["delta"], -1.0)
        # YN rating/votes must not affect 5-Star trend classification.
        self.assertEqual(self.by_uid["flat"]["category"], "flat")
        self.assertEqual(self.by_uid["flat"]["delta"], 0.0)
        self.assertEqual(self.by_uid["flat"]["new_votes"], 0)

    def test_new_and_low_votes(self):
        self.assertEqual(self.by_uid["few"]["category"], "new")
        self.assertIn("Too few", self.by_uid["few"]["trend_label"])
        self.assertEqual(self.by_uid["new"]["category"], "new")
        self.assertIn("New", self.by_uid["new"]["trend_label"])
        self.assertEqual(self.by_uid["new"]["spark"], "▄")

    def test_anomalies_rating_without_votes_impossible_jump_and_drop(self):
        self.assertEqual(self.by_uid["zero"]["category"], "anomaly")
        self.assertTrue(any("vote count is 0" in r
                            for r in self.by_uid["zero"]["reasons"]))
        self.assertEqual(self.by_uid["imp"]["category"], "anomaly")
        self.assertTrue(any("mathematically impossible" in r
                            for r in self.by_uid["imp"]["reasons"]))
        self.assertEqual(self.by_uid["drop"]["category"], "anomaly")
        self.assertTrue(any("dropped by 34" in r
                            for r in self.by_uid["drop"]["reasons"]))

    def test_counts_and_consistent_tracked_rated_numbers(self):
        counts = self.model["counts"]
        self.assertEqual(sum(counts.values()), len(self.model["maps"]))
        self.assertEqual(self.model["tracked"], 8)
        self.assertEqual(self.model["rated"], 8)
        md = vr.render_markdown(self.model)
        self.assertIn("8 rated of 8 tracked", md)
        for cat in ("Rising", "Falling", "Flat", "Too few", "Anomaly"):
            self.assertIn(cat, md)
        self.assertIn("| Map | Author | Trend | 5★ Sparkline | "
                      "Start → Now | Δ 5★ | Votes (Start → Now) | New 5★ |", md)
        self.assertIn("`▁", md)  # at least one real sparkline


class SvgAndHtmlTest(unittest.TestCase):
    def setUp(self):
        hist = [
            snapshot("2026-12-25 10:00 UTC", [
                hmap("a", "Alpha &#039;Map&#039;", 4.0, 10),
                hmap("b", "Beta Map", 4.0, 20),
            ]),
            snapshot("2026-12-26 10:00 UTC", [
                hmap("a", "Alpha &#039;Map&#039;", 4.5, 10),
                hmap("b", "Beta Map", 3.5, 21),
            ]),
        ]
        current = [
            cmap("a", "Alpha &#039;Map&#039;", 4.5, 10, "alice", "Stadium"),
            cmap("b", "Beta Map", 3.5, 21, "bob", "Canyon"),
            cmap("c", "Gamma Map", 4.0, 1, "carol", "Lagoon"),
        ]
        self.model = vr.build_model(hist, current, now=NOW)

    def test_svg_rendering_has_no_nan_or_none(self):
        overview = vr.render_overview_svg(self.model["overview"],
                                          self.model["dates"])
        risers = vr.render_line_chart_svg(
            "Risers", "sub", [{"label": "Alpha", "color": "#16a34a",
                               "points": [(0, 4.0), (2, 4.5)]}],
            self.model["dates"])
        empty = vr.render_line_chart_svg("Empty", "sub", [],
                                         self.model["dates"])
        for svg in (overview, risers, empty):
            self.assertIn("<svg", svg)
            self.assertRegex(svg, r"</svg>\s*$")
            self.assertNotIn("NaN", svg)
            self.assertNotIn("None", svg)

    def test_generate_writes_markdown_charts_and_explorer(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            history = tmp / "vote_history.json"
            history.write_text(json.dumps({"snapshots": [
                snapshot("2026-12-25 10:00 UTC", [
                    hmap("a", "Alpha &#039;Map&#039;", 4.0, 10),
                    hmap("b", "Beta Map", 4.0, 20),
                ]),
                snapshot("2026-12-26 10:00 UTC", [
                    hmap("a", "Alpha &#039;Map&#039;", 4.5, 10),
                    hmap("b", "Beta Map", 3.5, 21),
                ]),
            ]}), encoding="utf-8")
            current = [
                cmap("a", "Alpha &#039;Map&#039;", 4.5, 10, "alice", "Stadium"),
                cmap("b", "Beta Map", 3.5, 21, "bob", "Canyon"),
                cmap("c", "Gamma Map", 4.0, 1, "carol", "Lagoon"),
            ]
            model = vr.generate_vote_report(
                current_maps=current, history_path=history,
                report_path=tmp / "vote_report.md",
                charts_dir=tmp / "charts",
                explorer_path=tmp / "vote_history.html",
                now=NOW)
            self.assertIsNotNone(model)
            md = (tmp / "vote_report.md").read_text(encoding="utf-8")
            self.assertIn("[Interactive per-map charts](reports/vote_history.html)", md)
            self.assertIn("Alpha 'Map'", md)
            self.assertNotIn("&#039;", md)
            self.assertIn("![Top 5★ risers](reports/charts/vote_trends_risers.svg)", md)
            for name in ("vote_trends_overview.svg", "vote_trends_risers.svg",
                         "vote_trends_fallers.svg"):
                svg = (tmp / "charts" / name).read_text(encoding="utf-8")
                self.assertIn("<svg", svg)
                self.assertNotIn("NaN", svg)
                self.assertNotIn("None", svg)

            html_doc = (tmp / "vote_history.html").read_text(encoding="utf-8")
            self.assertIn("<script>", html_doc)
            self.assertNotIn("<script src", html_doc.lower())
            self.assertNotIn("https://", html_doc.lower())
            self.assertNotIn("http://", html_doc.lower())
            self.assertIn("IntersectionObserver", html_doc)
            self.assertIn("localStorage", html_doc)
            self.assertIn("@media print", html_doc)
            self.assertIn("New / Low votes", html_doc)
            for env in ("Stadium", "Canyon", "Lagoon", "Valley"):
                self.assertIn(env, html_doc)
            match = re.search(r"const DATA = (\{.*?\});\n\(function", html_doc, re.S)
            self.assertIsNotNone(match)
            data = json.loads(match.group(1))
            self.assertEqual(len(data["maps"]), 3)
            self.assertEqual(len(data["dates"]), 3)
            self.assertEqual(data["maps"][0]["n"], "Alpha 'Map'")
            self.assertEqual(data["maps"][0]["c"], "rising")
            self.assertTrue(data["maps"][0]["p"])
            self.assertEqual(data["maps"][2]["c"], "new")
            self.assertNotIn("NaN", html_doc)
            self.assertNotIn("None", html_doc)

    def test_append_snapshot_skips_identical_and_appends_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "vote_history.json"
            history.write_text(json.dumps({"snapshots": [
                snapshot("2026-12-26 10:00 UTC", [
                    hmap("a", "Alpha", 4.0, 10),
                ]),
            ]}), encoding="utf-8")
            same = [cmap("a", "Alpha", 4.0, 10)]
            self.assertEqual(vr.append_history_snapshot(history, same, NOW), 1)
            changed = [cmap("a", "Alpha", 4.2, 11)]
            self.assertEqual(vr.append_history_snapshot(history, changed, NOW), 2)
            saved = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["snapshots"]), 2)
            self.assertEqual(saved["snapshots"][-1]["maps"][0]["stars_total"], 11)


if __name__ == "__main__":
    unittest.main()
