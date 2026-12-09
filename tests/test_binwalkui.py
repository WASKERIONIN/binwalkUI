"""Small stdlib-only regression checks for the BinwalkUI helper layer."""
from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from binwalkui import engine, installer, preview, store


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


class InstallerTests(unittest.TestCase):
    def test_windows_rustup_target_architecture(self):
        with patch("binwalkui.installer.platform.machine", return_value="AMD64"):
            self.assertEqual(installer._rustup_target(), "x86_64-pc-windows-msvc")
        with patch("binwalkui.installer.platform.machine", return_value="ARM64"):
            self.assertEqual(installer._rustup_target(), "aarch64-pc-windows-msvc")

    def test_fallback_command_uses_official_rustup_installer(self):
        with patch("binwalkui.installer.platform.machine", return_value="AMD64"):
            command = installer._windows_rustup_manual_command()
        self.assertIn("static.rust-lang.org/rustup/dist/x86_64-pc-windows-msvc/rustup-init.exe", command)
        self.assertIn("--profile minimal", command)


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
