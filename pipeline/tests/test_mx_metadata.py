"""Tests for UID-verified MX metadata and missing-cell planning."""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline


class MetadataTests(unittest.TestCase):
    def test_datetime_normalisation(self):
        self.assertEqual(pipeline.normalise_mx_datetime("2015-03-08T20:33:27.033Z"),
                         "2015-03-08 20:33:27")
        self.assertEqual(pipeline.normalise_mx_datetime("2024-01-01T01:00:00+01:00"),
                         "2024-01-01 00:00:00")
        self.assertEqual(pipeline.normalise_mx_datetime("Date(2015,2,8,20,33,27)"),
                         "2015-03-08 20:33:27")
        for value in ("2024-02-31 00:00:00", "unknown", "", None):
            self.assertEqual(pipeline.normalise_mx_datetime(value), "")

    def test_fetch_rejects_mismatched_uid_and_checks_fallback(self):
        responses = [
            {"TrackID": 1, "TrackUID": "other"},
            {"Results": [{"MapId": 2, "MapUid": "wanted"}]},
            {"TrackID": 2, "TrackUID": "wanted", "AuthorLogin": "mapper"},
        ]
        with mock.patch.object(pipeline, "http_get", side_effect=map(json.dumps, responses)):
            self.assertEqual(pipeline.fetch_mx("wanted")["AuthorLogin"], "mapper")
        with mock.patch.object(pipeline, "http_get", side_effect=[
            '{"TrackID": 1, "TrackUID": "other"}', '{"Results": []}',
        ]):
            self.assertEqual(pipeline.fetch_mx("wanted"), {})

    def test_only_exact_uid_and_missing_fields_are_planned(self):
        columns = {"uid": 0, "author": 1, "uploaded": 2}
        rows = [
            ["a", "mapper", ""], ["a", "", ""], ["b", "", ""], ["c", "", ""],
        ]
        def lookup(uid):
            if uid == "a":
                return {"TrackUID": "a", "UploadedAt": "2024-03-01T12:00:00Z"}
            return {"TrackUID": "different", "AuthorLogin": "wrong"}
        with mock.patch.object(pipeline.time, "sleep"):
            updates, unresolved = pipeline.plan_mx_metadata(rows, columns, lookup)
        self.assertEqual(updates, {"a": {"uploaded": "2024-03-01 12:00:00", "author": "mapper"}})
        self.assertEqual(unresolved, ["b", "c"])

    def test_conflicting_duplicates_are_not_copied(self):
        with mock.patch.object(pipeline.time, "sleep"):
            updates, unresolved = pipeline.plan_mx_metadata(
                [["a", "one", ""], ["a", "two", ""], ["a", "", ""]],
                {"uid": 0, "author": 1, "uploaded": 2}, lambda uid: {})
        self.assertEqual(updates, {})
        self.assertEqual(unresolved, ["a"])

    def test_exact_uid_preferred_over_first_name_match(self):
        with mock.patch.object(pipeline, "fetch_mx", return_value={}), \
             mock.patch.object(pipeline, "search_mx_by_name", return_value=[
                 {"MapId": 1, "MapUid": "other"},
                 {"MapId": 2, "MapUid": "wanted", "IsPublic": True, "IsListed": True},
             ]):
            self.assertEqual(pipeline.resolve_mx_link("wanted", "Map")["map_id"], 2)


if __name__ == "__main__":
    unittest.main()
