#!/usr/bin/env python3
"""Tests for the MX link resolver in pipeline/pipeline.py.

Run with:  python3 -m unittest discover -s pipeline/tests -v
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PIPELINE_DIR = Path(__file__).resolve().parents[1]
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import pipeline  # noqa: E402


class NormaliseNameTest(unittest.TestCase):
    def test_entities_whitespace_and_case(self):
        self.assertEqual(
            pipeline.normalise_map_name("Pursuit - Tom &amp; Jerry"),
            pipeline.normalise_map_name("pursuit - tom & jerry"),
        )

    def test_collapses_repeated_spaces(self):
        self.assertEqual(
            pipeline.normalise_map_name("F l a r i s  b y  K i K i"),
            "f l a r i s b y k i k i",
        )

    def test_empty(self):
        self.assertEqual(pipeline.normalise_map_name(None), "")


class VisibilityTest(unittest.TestCase):
    def test_public(self):
        self.assertEqual(
            pipeline.mx_visibility({"Unlisted": False, "Unreleased": False,
                                    "Downloadable": True}),
            "public",
        )

    def test_unlisted(self):
        self.assertEqual(pipeline.mx_visibility({"Unlisted": True}), "unlisted")

    def test_unreleased_wins_over_unlisted(self):
        self.assertEqual(
            pipeline.mx_visibility({"Unreleased": True, "Unlisted": True}),
            "unreleased",
        )

    def test_not_downloadable_is_private(self):
        self.assertEqual(
            pipeline.mx_visibility({"Downloadable": False}), "private"
        )

    def test_empty_info(self):
        self.assertEqual(pipeline.mx_visibility({}), "not found")


class ResolveMxLinkTest(unittest.TestCase):
    def _resolve(self, mx, search, uid="uid", name="Map"):
        with mock.patch.object(pipeline, "fetch_mx", return_value=mx), \
             mock.patch.object(pipeline, "search_mx_by_name", return_value=search):
            return pipeline.resolve_mx_link(uid, name)

    def test_found_by_uid(self):
        info = self._resolve(
            {"TrackID": 123, "Unlisted": False, "Downloadable": True},
            [],
        )
        self.assertEqual(info["map_id"], 123)
        self.assertEqual(info["url"], "https://tm.mania.exchange/mapshow/123")
        self.assertEqual(info["status"], "public")
        self.assertEqual(info["source"], "uid")

    def test_found_by_uid_unlisted(self):
        info = self._resolve({"TrackID": 123, "Unlisted": True}, [])
        self.assertEqual(info["status"], "unlisted")

    def test_name_search_same_uid_uses_visibility_fields(self):
        info = self._resolve(
            {},
            [{"MapId": 55, "MapUid": "uid", "IsListed": False, "IsPublic": True}],
        )
        self.assertEqual(info["map_id"], 55)
        self.assertEqual(info["status"], "unlisted")
        self.assertEqual(info["source"], "uid search")

    def test_name_search_same_uid_private(self):
        info = self._resolve(
            {},
            [{"MapId": 55, "MapUid": "uid", "IsListed": True, "IsPublic": False}],
        )
        self.assertEqual(info["status"], "private")

    def test_name_match_different_uid_is_flagged(self):
        info = self._resolve(
            {},
            [{"MapId": 77, "MapUid": "other", "IsListed": True, "IsPublic": True}],
        )
        self.assertEqual(info["map_id"], 77)
        self.assertEqual(info["status"], "name match")
        self.assertEqual(info["source"], "name search")

    def test_not_found(self):
        info = self._resolve({}, [])
        self.assertEqual(info, {"map_id": "", "url": "", "status": "not found",
                                "source": ""})


class MxLinksCacheTest(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "mx_links.json"
            with mock.patch.object(pipeline, "MX_LINKS_CACHE", cache):
                self.assertEqual(pipeline.load_mx_links_cache(), {})
                pipeline.save_mx_links_cache(
                    {"uid": {"map_id": 1, "url": "u", "status": "public"}}
                )
                self.assertEqual(
                    pipeline.load_mx_links_cache(),
                    {"uid": {"map_id": 1, "url": "u", "status": "public"}},
                )
                with open(cache, encoding="utf-8") as f:
                    self.assertIn("generated", json.load(f))

    def test_corrupt_cache_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "mx_links.json"
            cache.write_text("{not json", encoding="utf-8")
            with mock.patch.object(pipeline, "MX_LINKS_CACHE", cache):
                self.assertEqual(pipeline.load_mx_links_cache(), {})


if __name__ == "__main__":
    unittest.main()
