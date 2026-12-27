import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import periodic_report as report
import audit_vote_data as audit


class VoteAuditTests(unittest.TestCase):
    def test_invalid_nonempty_values_are_reported(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(report._parse_count("broken"), 0)
            self.assertEqual(report._parse_rating("bad"), 0)
        self.assertIn("WARNING", stderr.getvalue())
        for value in ("broken", "-1", 1.5, True):
            with self.assertRaises(ValueError):
                report._parse_count(value, strict=True)
        self.assertEqual(report._parse_rating("3,4/5", strict=True), 3.4)
        with self.assertRaises(ValueError):
            report._parse_rating("6/5", strict=True)

    def test_duplicate_uids_are_excluded_from_comparisons(self):
        with contextlib.redirect_stderr(io.StringIO()):
            index = report.index_maps_by_uid([{"uid": "a"}, {"uid": "a"}, {"uid": "b"}])
        self.assertEqual(set(index), {"b"})
        with self.assertRaises(ValueError), contextlib.redirect_stderr(io.StringIO()):
            report.append_snapshot([{"uid": "a"}, {"uid": "a"}])

    def test_fetch_warns_about_duplicate_uids_and_bad_cells(self):
        labels = ["#", "Map name", "Author login", "Environment", "Uploaded at", "UID",
                  "MapType", "YN Rating", "YN Votes", "5-Star Avg", "5-Star Total", "Notes"]

        def cell(value):
            return None if value is None else {"v": value}

        rows = []
        for uid, avg, total in (("a", "3.4/5", "bad"), ("a", "n/a", 5), ("b", "4.0/5", 10)):
            values = [1, "Test map", "author", "Lagoon", "", uid, "",
                      "0.0/5", 0, avg, total, ""]
            rows.append({"c": [cell(v) for v in values]})
        gviz = "google.visualization.Query.setResponse(" + json.dumps({
            "table": {"cols": [{"label": l} for l in labels], "rows": rows}
        }) + ");"
        stderr = io.StringIO()
        with mock.patch.object(report, "http_get", return_value=gviz), \
                contextlib.redirect_stderr(stderr):
            maps = report.fetch_sheet_maps()
        self.assertEqual(len(maps), 3)
        self.assertEqual([m["stars_total"] for m in maps], [0, 5, 10])
        self.assertEqual([m["stars_avg"] for m in maps], [3.4, 0.0, 4.0])
        err = stderr.getvalue()
        self.assertIn("duplicate UID 'a'", err)
        self.assertIn("row 2 (UID a) 5-Star Total", err)
        self.assertIn("row 3 (UID a) 5-Star Avg", err)

    def test_audit_keeps_raw_values_and_history_changes(self):
        labels = ["#", "Map name", "Author login", "Environment", "Uploaded at", "UID",
                  "MapType", "YN Rating", "YN Votes", "5-Star Avg", "5-Star Total", "Notes"]
        def row(uid, count):
            values = [1, "Goal Hunt - Lagoon A08!", "author", "Lagoon", "", uid, "",
                      "0.0/5", 0, "3.4/5", count, ""]
            return {"c": [{"v": v, "f": str(v)} for v in values]}
        table = {"cols": [{"label": l} for l in labels],
                 "rows": [row("a", "bad"), row("a", 0), row("b", 54)]}
        snaps = [{"timestamp": "1", "maps": [{"uid": "a", "name": "Goal Hunt - Lagoon A08!",
                                               "stars_avg": 3.4, "stars_total": 54}]},
                 {"timestamp": "2", "maps": [{"uid": "a", "name": "Goal Hunt - Lagoon A08!",
                                               "stars_avg": 3.4, "stars_total": 0}]}]
        result = audit.audit(table, snaps)
        self.assertEqual(len(result["duplicate_uids"]["a"]), 2)
        self.assertEqual(len(result["same_name_different_uids"]), 1)
        self.assertEqual(result["invalid_star_cells"][0]["cell"], {"v": "bad", "f": "bad"})
        self.assertEqual(len(result["target_history_changes"]["a"]), 2)


if __name__ == "__main__":
    unittest.main()
