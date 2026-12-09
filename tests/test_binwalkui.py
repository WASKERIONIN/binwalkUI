"""Small stdlib-only regression checks for the BinwalkUI helper layer."""
from __future__ import annotations

import unittest
from pathlib import Path

from binwalkui import engine, preview, store


class PreviewTests(unittest.TestCase):
    def test_detects_embedded_squashfs_signature(self):
        result = preview.flash_scan(Path("tests/inputs/squashfs.bin"))
        self.assertGreater(result["count"], 0)
        self.assertIn("squashfs", result["names"])
        self.assertTrue(result["entropy"])
        self.assertEqual(len(result["crc32"]), 8)

    def test_detects_gzip_fixture(self):
        result = preview.flash_scan(Path("tests/inputs/gzip.bin"))
        self.assertIn("gzip", result["names"])
        self.assertLessEqual(result["entropy_avg"], 8)

    def test_empty_input_has_empty_entropy(self):
        self.assertEqual(preview.entropy_blocks(b""), [])


class SummaryTests(unittest.TestCase):
    def test_summary_sorts_offsets_and_estimates_extents(self):
        raw = [
            {"Analysis": {"file_map": [
                {"offset": 20, "name": "gzip", "confidence": 250},
                {"offset": 4, "name": "zip", "confidence": 128},
            ], "extractions": {}}}
        ]
        result = engine.summarize(raw, 100)
        self.assertEqual([x["offset"] for x in result["items"]], [4, 20])
        self.assertEqual(result["items"][0]["extent"], 16)
        self.assertEqual(result["count"], 2)

    def test_safe_name_strips_directory_components(self):
        self.assertEqual(store.safe_name("../../firmware.bin"), "firmware.bin")


if __name__ == "__main__":
    unittest.main()
