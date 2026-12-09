"""Small stdlib-only regression checks for the BinwalkUI helper layer."""
from __future__ import annotations

import hashlib
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from binwalkui import engine, installer, preview, store, video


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


class VideoTriageTests(unittest.TestCase):
    def test_parses_mp4_and_hashes_entire_file(self):
        ftyp = struct.pack(">I4s4sI", 16, b"ftyp", b"isom", 0)
        mdat = struct.pack(">I4s", 12, b"mdat") + b"data"
        moov = struct.pack(">I4s", 8, b"moov")
        content = ftyp + mdat + moov
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.mp4"
            path.write_bytes(content)
            report = video.analyze_video(path)
        self.assertEqual(report["analysis"]["container"]["format"], "mp4")
        self.assertEqual(report["file"]["sha256"], hashlib.sha256(content).hexdigest())
        self.assertEqual(report["summary"]["verdict"], "no_obvious_indicators")

    def test_finds_marker_split_across_read_boundary(self):
        marker = b"PK\x03\x04"
        content = b"x" * (video.READ_BLOCK - 2) + marker + b"tail"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "boundary.bin"
            path.write_bytes(content)
            hits, _ = video._embedded_findings(path, len(content))
        self.assertTrue(any(x["kind"] == "zip-local-header" and x["offset"] == video.READ_BLOCK - 2 for x in hits))

    def test_reports_embedded_pe_as_indicator(self):
        ftyp = struct.pack(">I4s4sI", 16, b"ftyp", b"isom", 0)
        payload = bytearray(96)
        payload[:2] = b"MZ"
        payload[0x3C:0x40] = struct.pack("<I", 0x40)
        payload[0x40:0x44] = b"PE\0\0"
        mdat = struct.pack(">I4s", 8 + len(payload), b"mdat") + payload
        moov = struct.pack(">I4s", 8, b"moov")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.mp4"
            path.write_bytes(ftyp + mdat + moov)
            report = video.analyze_video(path)
        kinds = {x["kind"] for x in report["analysis"]["embedded_indicators"]}
        self.assertIn("embedded-pe-executable", kinds)
        self.assertEqual(report["summary"]["verdict"], "needs_review")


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
