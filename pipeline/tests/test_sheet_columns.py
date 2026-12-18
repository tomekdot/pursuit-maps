#!/usr/bin/env python3
"""Tests for pipeline/sheet_columns.py (and the payload it validates).

Run with:  python3 -m unittest discover -s pipeline/tests -v
"""

import sys
import unittest
from pathlib import Path

PIPELINE_DIR = Path(__file__).resolve().parents[1]
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import sheet_columns as sc  # noqa: E402
import pipeline  # noqa: E402

NEW_HEADER = [
    "#", "Map name", "Author login", "Environment", "Uploaded at", "UID", "MapType",
    "YN Rating", "YN Votes", "5-Star Avg", "5-Star Total", "Notes",
]
OLD_HEADER = [
    "#", "Map name", "Author login", "Environment", "Uploaded at", "UID", "MapType",
    "Notes", "YN Rating", "YN Votes", "5-Star Avg", "5-Star Total",
]


class ResolveColumnsTest(unittest.TestCase):
    def test_current_layout_votes_in_h_to_k_notes_in_l(self):
        cols = sc.resolve_columns(NEW_HEADER, strict=True)
        self.assertEqual(cols["yn_rating"], 7)   # H
        self.assertEqual(cols["yn_votes"], 8)    # I
        self.assertEqual(cols["stars_avg"], 9)   # J
        self.assertEqual(cols["stars_total"], 10)  # K
        self.assertEqual(cols["notes"], 11)      # L

    def test_legacy_layout_still_resolves_by_name(self):
        cols = sc.resolve_columns(OLD_HEADER, strict=True)
        self.assertEqual(cols["notes"], 7)       # H
        self.assertEqual(cols["yn_rating"], 8)   # I
        self.assertEqual(cols["yn_votes"], 9)
        self.assertEqual(cols["stars_avg"], 10)
        self.assertEqual(cols["stars_total"], 11)

    def test_layout_is_order_independent(self):
        labels = [
            "#", "Map name", "Author login", "Environment", "Uploaded at", "UID",
            "MapType", "Notes", "5-Star Total", "5-Star Avg", "YN Votes", "YN Rating",
        ]
        cols = sc.resolve_columns(labels, strict=True)
        self.assertEqual(cols["notes"], 7)
        self.assertEqual(cols["stars_total"], 8)
        self.assertEqual(cols["stars_avg"], 9)
        self.assertEqual(cols["yn_votes"], 10)
        self.assertEqual(cols["yn_rating"], 11)

    def test_header_aliases(self):
        labels = NEW_HEADER[:]
        labels[9] = "5\u2605 Avg"
        labels[10] = "5 Star Total"
        cols = sc.resolve_columns(labels, strict=True)
        self.assertEqual(cols["stars_avg"], 9)
        self.assertEqual(cols["stars_total"], 10)

    def test_missing_header_raises_in_strict_mode(self):
        with self.assertRaises(sc.ColumnLayoutError):
            sc.resolve_columns(["#", "Map name"], strict=True)

    def test_missing_header_falls_back_to_canonical_position(self):
        cols = sc.resolve_columns(["#", "Map name"])
        self.assertEqual(cols["yn_rating"], 7)
        self.assertEqual(cols["notes"], 11)

    def test_header_problems_reports_missing_and_duplicates(self):
        problems = sc.header_problems(["#", "Map name", "YN Rating", "YN Rating"])
        self.assertTrue(any("duplicate header YN Rating" in p for p in problems))
        self.assertTrue(any("missing header Notes" in p for p in problems))
        self.assertFalse(any("Map name" in p for p in problems))


class ClassifyTest(unittest.TestCase):
    def test_shapes(self):
        self.assertEqual(sc.classify("3.4/5"), "rating")
        self.assertEqual(sc.classify("0.0/5"), "rating")
        self.assertEqual(sc.classify("110"), "count")
        self.assertEqual(sc.classify(110), "count")
        self.assertEqual(sc.classify(30.0), "count")
        self.assertEqual(sc.classify("no OffZone wall"), "text")
        self.assertEqual(sc.classify(""), "empty")
        self.assertEqual(sc.classify(None), "empty")
        self.assertEqual(sc.classify("3.8"), "text")


class ValidateRowTest(unittest.TestCase):
    VALID = {"yn_rating": "3.4/5", "yn_votes": "110",
             "stars_avg": "3.8/5", "stars_total": "505", "notes": "no OffZone wall"}

    def test_valid_row_has_no_problems(self):
        self.assertEqual(sc.validate_row(self.VALID), [])

    def test_empty_values_are_allowed(self):
        self.assertEqual(sc.validate_row({k: "" for k in self.VALID}), [])

    def test_rating_in_yn_votes_is_rejected(self):
        bad = dict(self.VALID, yn_votes="3.4/5")
        problems = sc.validate_row(bad)
        self.assertEqual(len(problems), 1)
        self.assertIn("yn_votes", problems[0])
        self.assertIn("expected count", problems[0])

    def test_rating_in_stars_total_is_rejected(self):
        bad = dict(self.VALID, stars_total="3.8/5")
        problems = sc.validate_row(bad)
        self.assertTrue(any(p.startswith("stars_total=") for p in problems))

    def test_count_in_yn_rating_is_rejected(self):
        bad = dict(self.VALID, yn_rating="110")
        problems = sc.validate_row(bad)
        self.assertTrue(any(p.startswith("yn_rating=") for p in problems))

    def test_count_in_notes_is_rejected(self):
        bad = dict(self.VALID, notes="505")
        problems = sc.validate_row(bad)
        self.assertEqual(len(problems), 1)
        self.assertIn("notes", problems[0])
        self.assertIn("expected text", problems[0])

    def test_rating_in_notes_is_rejected(self):
        bad = dict(self.VALID, notes="3.8/5")
        problems = sc.validate_row(bad)
        self.assertTrue(any(p.startswith("notes=") for p in problems))


class RepairPlanTest(unittest.TestCase):
    def test_shifted_row_moves_block_left(self):
        values = {"yn_rating": "", "yn_votes": "2.7/5", "stars_avg": "140",
                  "stars_total": "3.4/5", "notes": "103"}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "shift_left")
        self.assertEqual(plan["changes"], {
            "yn_rating": "2.7/5", "yn_votes": "140",
            "stars_avg": "3.4/5", "stars_total": "103", "notes": "",
        })
        self.assertTrue(plan["notes_cleared"])
        self.assertFalse(plan["notes_preserved"])

    def test_shifted_row_keeps_text_note_and_never_uses_it_as_total(self):
        values = {"yn_rating": "", "yn_votes": "3.4/5", "stars_avg": "110",
                  "stars_total": "3.8/5", "notes": "no OffZone wall"}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "shift_left")
        self.assertEqual(plan["changes"]["yn_rating"], "3.4/5")
        self.assertEqual(plan["changes"]["yn_votes"], "110")
        self.assertEqual(plan["changes"]["stars_avg"], "3.8/5")
        self.assertEqual(plan["changes"]["stars_total"], "")
        self.assertNotIn("notes", plan["changes"])  # left as-is
        self.assertTrue(plan["notes_preserved"])

    def test_partial_shift_where_h_is_already_rating_completes_the_move(self):
        # Live sheet pattern (10 rows): H already has the rating, I..L still
        # hold [duplicate rating, count, rating, count].
        values = {"yn_rating": "0.0/5", "yn_votes": "0.0/5", "stars_avg": "0",
                  "stars_total": "3.2/5", "notes": "30"}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "shift_left")
        self.assertEqual(plan["changes"], {
            "yn_votes": "0", "stars_avg": "3.2/5",
            "stars_total": "30", "notes": "",
        })
        self.assertTrue(plan["notes_cleared"])
        self.assertFalse(plan["notes_preserved"])
        self.assertNotIn("yn_rating", plan["changes"])

    def test_partial_shift_with_text_note_keeps_note(self):
        values = {"yn_rating": "3.4/5", "yn_votes": "3.4/5", "stars_avg": "504",
                  "stars_total": "3.5/5", "notes": "no OffZone wall"}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "shift_left")
        self.assertEqual(plan["changes"], {
            "yn_votes": "504", "stars_avg": "3.5/5", "stars_total": "",
        })
        self.assertTrue(plan["notes_preserved"])
        self.assertFalse(plan["notes_cleared"])

    def test_aligned_row_is_left_alone(self):
        values = {"yn_rating": "1.5/5", "yn_votes": "5", "stars_avg": "2.5/5",
                  "stars_total": "10", "notes": "already ok"}
        self.assertIsNone(sc.plan_repair_row(values))

    def test_shifted_row_with_stray_count_in_h_is_still_shifted(self):
        # Live sheet pattern (165 rows): H holds a stray '0', I..L is the block
        values = {"yn_rating": "0", "yn_votes": "0.0/5", "stars_avg": "0",
                  "stars_total": "4.0/5", "notes": "50"}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "shift_left")
        self.assertEqual(plan["changes"], {
            "yn_rating": "0.0/5", "yn_votes": "0",
            "stars_avg": "4.0/5", "stars_total": "50", "notes": "",
        })
        self.assertTrue(plan["notes_cleared"])
        self.assertFalse(plan["notes_preserved"])

    def test_old_layout_note_in_h_moves_to_notes_l(self):
        # First layout: H = Notes (text), I..L = vote block
        values = {"yn_rating": "no OffZone wall", "yn_votes": "3.4/5", "stars_avg": "110",
                  "stars_total": "3.8/5", "notes": "505"}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "shift_left")
        self.assertEqual(plan["changes"], {
            "yn_rating": "3.4/5", "yn_votes": "110", "stars_avg": "3.8/5",
            "stars_total": "505", "notes": "no OffZone wall",
        })
        self.assertTrue(plan["notes_preserved"])
        self.assertTrue(plan["notes_cleared"])

    def test_old_layout_note_in_h_kept_when_l_is_empty(self):
        values = {"yn_rating": "keep me", "yn_votes": "0.0/5", "stars_avg": "0",
                  "stars_total": "3.2/5", "notes": ""}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "shift_left")
        self.assertEqual(plan["changes"]["notes"], "keep me")
        self.assertEqual(plan["changes"]["stars_total"], "")
        self.assertTrue(plan["notes_preserved"])
        self.assertFalse(plan["notes_cleared"])

    def test_note_in_h_and_note_in_l_are_merged_not_lost(self):
        values = {"yn_rating": "first note", "yn_votes": "3.4/5", "stars_avg": "110",
                  "stars_total": "3.8/5", "notes": "second note"}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "shift_left")
        self.assertEqual(plan["changes"]["notes"], "first note | second note")
        self.assertEqual(plan["changes"]["stars_total"], "")

    def test_aligned_row_with_stray_count_in_notes_clears_only_notes(self):
        values = {"yn_rating": "1.5/5", "yn_votes": "5", "stars_avg": "2.5/5",
                  "stars_total": "10", "notes": "30"}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "clear_notes")
        self.assertEqual(plan["changes"], {"notes": ""})

    def test_rating_in_notes_is_flagged_but_not_deleted(self):
        values = {"yn_rating": "1.5/5", "yn_votes": "5", "stars_avg": "2.5/5",
                  "stars_total": "10", "notes": "3.4/5"}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "unrecognised")
        self.assertEqual(plan["changes"], {})

    def test_unrecognised_row_is_not_touched(self):
        values = {"yn_rating": 0, "yn_votes": "0", "stars_avg": "",
                  "stars_total": "86", "notes": ""}
        plan = sc.plan_repair_row(values)
        self.assertEqual(plan["action"], "unrecognised")
        self.assertEqual(plan["changes"], {})

    def test_plan_and_summary(self):
        rows = [
            (2, {"yn_rating": "", "yn_votes": "2.7/5", "stars_avg": "140",
                 "stars_total": "3.4/5", "notes": "103"}),
            (3, {"yn_rating": "", "yn_votes": "3.4/5", "stars_avg": "110",
                 "stars_total": "3.8/5", "notes": "no OffZone wall"}),
            (4, {"yn_rating": "1.0/5", "yn_votes": "5", "stars_avg": "2.0/5",
                 "stars_total": "10", "notes": "fine"}),
        ]
        plan = sc.plan_repair(rows)
        self.assertEqual([p["row"] for p in plan], [2, 3])
        summary = sc.summarise_plan(plan)
        self.assertEqual(summary["shift_left"], 2)
        self.assertEqual(summary["notes_preserved"], 1)
        self.assertEqual(summary["notes_cleared"], 1)
        self.assertEqual(summary["unrecognised"], 0)


class NotesColumnTest(unittest.TestCase):
    def test_notes_problems_flags_counts_and_ratings_only(self):
        rows = [(2, "30"), (3, "3.4/5"), (4, 30), (5, "no OffZone wall"), (6, ""), (7, 12)]
        problems = sc.notes_problems(rows)
        self.assertEqual([p[0] for p in problems], [2, 3, 4, 7])
        self.assertEqual(problems[0][2], "count")
        self.assertEqual(problems[1][2], "rating")

    def test_summarise_notes(self):
        rows = [(2, "30"), (3, "3.4/5"), (4, "real note"), (5, "")]
        self.assertEqual(sc.summarise_notes(rows),
                         {"text": 1, "numeric": 1, "rating": 1})

    def test_plan_notes_repair_separates_clear_from_review(self):
        rows = [(2, "30"), (3, "3.4/5"), (4, "real note")]
        plan = sc.plan_notes_repair(rows)
        self.assertEqual(plan, [
            {"row": 2, "action": "clear_notes", "value": "30"},
            {"row": 3, "action": "review", "value": "3.4/5"},
        ])


class VoteValuesTest(unittest.TestCase):
    def test_extracts_by_resolved_columns_not_fixed_indices(self):
        cols_new = sc.resolve_columns(NEW_HEADER)
        row = ["1", "Map", "a", "Stadium", "", "uid", "Type",
               "3.4/5", "110", "3.8/5", "505", "note"]
        values = sc.vote_values(row, cols_new)
        self.assertEqual(values["yn_rating"], "3.4/5")
        self.assertEqual(values["yn_votes"], "110")
        self.assertEqual(values["notes"], "note")

        cols_old = sc.resolve_columns(OLD_HEADER)
        old_row = ["1", "Map", "a", "Stadium", "", "uid", "Type",
                   "note", "3.4/5", "110", "3.8/5", "505"]
        values = sc.vote_values(old_row, cols_old)
        self.assertEqual(values["yn_rating"], "3.4/5")
        self.assertEqual(values["notes"], "note")


class VotesPayloadTest(unittest.TestCase):
    def test_payload_shapes_always_match_their_columns(self):
        feedback = [
            {"uid": "a", "yn_rating": 3.4, "yn_votes": 110, "stars_avg": 3.8, "stars_total": 505},
            {"uid": "b", "yn_rating": 0.0, "yn_votes": 0, "stars_avg": 0.0, "stars_total": 0},
            {"uid": "c", "yn_rating": 2.7, "yn_votes": 140, "stars_avg": 3.4, "stars_total": 103},
        ]
        votes = pipeline.build_votes_payload(feedback)
        for uid, row in votes.items():
            self.assertEqual(sc.validate_row(row), [], uid)
            self.assertEqual(sc.classify(row["yn_rating"]), "rating")
            self.assertEqual(sc.classify(row["stars_avg"]), "rating")
            self.assertEqual(sc.classify(row["yn_votes"]), "count")
            self.assertEqual(sc.classify(row["stars_total"]), "count")
            self.assertNotIn("notes", row)  # votes payload never targets Notes

    def test_rating_never_formatted_as_count(self):
        votes = pipeline.build_votes_payload([
            {"uid": "x", "yn_rating": 3.0, "yn_votes": 7, "stars_avg": 4.25, "stars_total": 19},
        ])
        row = votes["x"]
        self.assertEqual(row["yn_rating"], "3.0/5")
        self.assertEqual(row["stars_avg"], "4.2/5")
        self.assertEqual(row["yn_votes"], "7")
        self.assertFalse(sc.RATING_RE.match(row["yn_votes"]))
        self.assertFalse(sc.RATING_RE.match(row["stars_total"]))


if __name__ == "__main__":
    unittest.main()
