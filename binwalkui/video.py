"""Read-only, standard-library video triage. Never invokes a media decoder.

This module is a first-pass structural scan, not an antivirus engine. It hashes
all bytes, parses container headers, and searches for a small set of embedded
payload indicators. Any hit must be reviewed; media payloads naturally contain
arbitrary bytes and can create false positives.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

READ_BLOCK = 1024 * 1024
MAX_BOXES = 4096
MAX_HITS = 80
MAX_TEXT_HITS = 20

# A few high-signal markers. Presence is an indicator, not a malware verdict.
MARKERS = {
    "zip-local-header": b"PK\x03\x04",
    "elf-header": b"\x7fELF",
    "php-open-tag": b"<?php",
    "html-script-tag": b"<script",
    "shell-shebang": b"#!/bin/",
    "powershell-command": b"powershell",
    "windows-script": b"wscript.shell",
}
URL_RE = re.compile(rb"https?://[^\x00\s\"'<>]{6,180}", re.IGNORECASE)

VIDEO_EXTS = {
    "mp4": {".mp4", ".m4v", ".m4a"},
    "quicktime": {".mov", ".qt"},
    "matroska": {".mkv"},
    "webm": {".webm"},
    "avi": {".avi"},
    "flv": {".flv"},
    "ogg": {".ogv", ".ogg"},
    "mpeg-ts": {".ts", ".mts", ".m2ts"},
    "asf": {".asf", ".wmv", ".wma"},
    "mpeg-ps": {".mpg", ".mpeg", ".vob"},
}


def _box(fh, offset: int, limit: int) -> dict | None:
    if offset < 0 or offset + 8 > limit:
        return None
    fh.seek(offset)
    header = fh.read(16)
    if len(header) < 8:
        return None
    size32 = int.from_bytes(header[:4], "big")
    kind_raw = header[4:8]
    if not all(32 <= c <= 126 for c in kind_raw):
        return None
    kind = kind_raw.decode("ascii", "replace")
    head_len = 8
    if size32 == 1:
        if len(header) < 16:
            return None
        box_size = int.from_bytes(header[8:16], "big")
        head_len = 16
    elif size32 == 0:
        box_size = limit - offset
    else:
        box_size = size32
    if box_size < head_len or offset + box_size > limit:
        return None
    return {"type": kind, "offset": offset, "size": box_size, "header_size": head_len}


def _mp4_boxes(fh, total_size: int) -> tuple[list[dict], list[dict], int | None]:
    top: list[dict] = []
    nested: list[dict] = []
    containers = {"moov", "trak", "mdia", "minf", "stbl", "edts", "dinf", "mvex", "moof", "traf", "mfra", "udta", "ilst", "meta"}

    def walk(start: int, end: int, depth: int, out: list[dict]) -> int:
        pos = start
        while pos + 8 <= end and len(top) + len(nested) < MAX_BOXES:
            item = _box(fh, pos, end)
            if not item:
                break
            out.append({"type": item["type"], "offset": item["offset"], "size": item["size"]})
            if depth < 2 and item["type"] in containers:
                child_start = pos + item["header_size"]
                if item["type"] == "meta":  # FullBox version/flags preface
                    child_start += 4
                child_list = nested if depth == 0 else nested
                if child_start < pos + item["size"]:
                    walk(child_start, pos + item["size"], depth + 1, child_list)
            pos += item["size"]
            if item["size"] == 0:
                break
        return pos

    pos = walk(0, total_size, 0, top)
    trailing = total_size - pos if pos < total_size else 0
    return top, nested, trailing


def _container_info(path: Path, size: int) -> dict:
    info: dict = {"format": "unknown", "boxes": [], "tracks_hint": [], "warnings": []}
    suffix = path.suffix.lower()
    try:
        with path.open("rb") as fh:
            head = fh.read(4096)
            if len(head) >= 8 and head[4:8] == b"ftyp":
                info["format"] = "quicktime" if suffix in VIDEO_EXTS["quicktime"] else "mp4"
                top, nested, trailing = _mp4_boxes(fh, size)
                info["boxes"] = top[:60]
                info["metadata_boxes"] = nested[:100]
                info["brands"] = [b["type"] for b in top if b["type"] == "ftyp"]
                kinds = {x["type"] for x in top + nested}
                info["tracks_hint"] = sorted(kinds & {"trak", "vide", "soun", "avc1", "hvc1", "hev1", "av01", "vp09", "mp4a", "ac-3", "Opus"})
                if not any(b["type"] == "mdat" for b in top):
                    info["warnings"].append("В таблице верхнего уровня не найден mdat (обычно содержит медиаданные).")
                if not any(b["type"] == "moov" for b in top):
                    info["warnings"].append("Не найден верхнеуровневый moov; файл может быть неполным или нестандартным.")
                if trailing and trailing > 0:
                    info["trailing_bytes"] = trailing
                    info["warnings"].append("После последнего корректного MP4-бокса есть непрочитанный хвост.")
                return info

            if head.startswith(b"\x1aE\xdf\xa3"):
                doc = "unknown"
                # EBML DocType element: 42 82, followed by a vint length and bytes.
                for needle in (b"\x42\x82\x84webm", b"\x42\x82\x88matroska"):
                    if needle in head:
                        doc = "webm" if b"webm" in needle else "matroska"
                        break
                if doc == "unknown":
                    doc = "webm" if suffix == ".webm" else "matroska"
                info["format"] = doc
                info["doctype"] = doc
                info["ebml_header"] = head[:64].hex(" ")
                return info

            if head.startswith(b"RIFF") and head[8:12] == b"AVI ":
                info["format"] = "avi"
                declared = int.from_bytes(head[4:8], "little") + 8
                info["declared_size"] = declared
                if declared > size:
                    info["warnings"].append("RIFF-заголовок заявляет размер больше фактического файла (возможна обрезка).")
                elif declared < size:
                    info["trailing_bytes"] = size - declared
                    info["warnings"].append("После объявленного размера AVI есть дополнительные байты; проверьте вручную.")
                if b"XVID" in head or b"xvid" in head:
                    info["codec_hints"] = ["Xvid"]
                if b"MJPG" in head:
                    info.setdefault("codec_hints", []).append("Motion JPEG")
                return info

            if head.startswith(b"FLV"):
                info["format"] = "flv"
                info["version"] = head[3] if len(head) > 3 else None
                info["data_offset"] = int.from_bytes(head[5:9], "big") if len(head) >= 9 else None
                return info

            if head.startswith(b"OggS"):
                info["format"] = "ogg"
                info["codec_hints"] = [x for x in ("Theora" if b"theora" in head.lower() else None,
                                                      "Opus" if b"opushead" in head.lower() else None,
                                                      "Vorbis" if b"vorbis" in head.lower() else None) if x]
                return info

            if len(head) >= 376 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
                info["format"] = "mpeg-ts"
                info["packet_size"] = 188
                return info

            asf = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
            if head.startswith(asf):
                info["format"] = "asf"
                return info

            if head.startswith(b"\x00\x00\x01\xba") or head.startswith(b"\x00\x00\x01\xb3"):
                info["format"] = "mpeg-ps"
                return info
    except OSError as exc:
        info["warnings"].append(f"Не удалось прочитать контейнер: {exc}")
    return info


def _embedded_findings(path: Path, total: int) -> tuple[list[dict], list[str]]:
    hits: list[dict] = []
    urls: list[str] = []
    seen_urls: set[str] = set()
    overlap = b""
    pos = 0
    pe_checks = 0
    max_marker = max(map(len, MARKERS.values()))
    try:
        with path.open("rb") as fh, path.open("rb") as pe_fh:
            while True:
                chunk = fh.read(READ_BLOCK)
                if not chunk:
                    break
                data = overlap + chunk
                base = pos - len(overlap)
                for name, marker in MARKERS.items():
                    cursor = 0
                    while len(hits) < MAX_HITS:
                        idx = data.find(marker, cursor)
                        if idx < 0:
                            break
                        absolute = base + idx
                        # Skip overlap duplicates while still catching boundary-spanning matches.
                        if absolute + len(marker) > pos:
                            hits.append({"kind": name, "offset": absolute, "evidence": marker.decode("latin-1", "replace")})
                        cursor = idx + 1
                if len(hits) < MAX_HITS:
                    cursor = 0
                    while True:
                        idx = data.find(b"MZ", cursor)
                        if idx < 0:
                            break
                        absolute = base + idx
                        if absolute + 2 > pos and pe_checks < 256:
                            pe_checks += 1
                            try:
                                pe_fh.seek(absolute + 0x3C)
                                e_lfanew_raw = pe_fh.read(4)
                                e_lfanew = int.from_bytes(e_lfanew_raw, "little") if len(e_lfanew_raw) == 4 else -1
                                if 0 <= e_lfanew <= 16 * 1024 * 1024:
                                    pe_fh.seek(absolute + e_lfanew)
                                    if pe_fh.read(4) == b"PE\0\0":
                                        hits.append({"kind": "embedded-pe-executable", "offset": absolute, "evidence": "MZ + PE signature"})
                            except OSError:
                                pass
                        cursor = idx + 2
                        if len(hits) >= MAX_HITS:
                            break
                for m in URL_RE.finditer(data):
                    if base + m.end() <= pos:
                        continue
                    try:
                        value = m.group().decode("ascii", "replace")[:180]
                    except Exception:
                        continue
                    if value not in seen_urls:
                        seen_urls.add(value)
                        urls.append(value)
                    if len(urls) >= MAX_TEXT_HITS:
                        break
                pos += len(chunk)
                overlap = data[-(max_marker + 256):]
    except OSError:
        pass
    hits.sort(key=lambda x: x["offset"])
    return hits[:MAX_HITS], urls


def analyze_video(path: Path) -> dict:
    """Stream-hash and structurally inspect a local file without decoding it."""
    path = Path(path)
    stat = path.stat()
    sha = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(READ_BLOCK)
            if not chunk:
                break
            sha.update(chunk)

    container = _container_info(path, stat.st_size)
    findings, urls = _embedded_findings(path, stat.st_size)
    ext = path.suffix.lower()
    fmt = container.get("format", "unknown")
    expected_exts = VIDEO_EXTS.get(fmt, set())
    indicators: list[dict] = []

    if fmt == "unknown":
        indicators.append({"severity": "medium", "code": "unknown-container", "message": "Не удалось уверенно распознать известный видео-контейнер."})
    elif expected_exts and ext and ext not in expected_exts:
        indicators.append({"severity": "low", "code": "extension-mismatch", "message": f"Расширение {ext} не совпадает с распознанным контейнером {fmt}.", "evidence": {"extension": ext, "container": fmt}})

    for warning in container.get("warnings", []):
        indicators.append({"severity": "medium", "code": "container-anomaly", "message": warning})
    for item in findings:
        severity = "high" if item["kind"] in ("embedded-pe-executable", "elf-header", "shell-shebang", "php-open-tag", "html-script-tag", "powershell-command", "windows-script") else "medium"
        indicators.append({"severity": severity, "code": item["kind"], "message": "Найдена подозрительная сигнатура внутри файла; возможна ложная тревога из-за произвольных медиаданных.", "evidence": item})

    verdict = "needs_review" if indicators else "no_obvious_indicators"
    return {
        "schema": "binwalkui.video-report.v1",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "file": {"name": path.name, "size_bytes": stat.st_size, "sha256": sha.hexdigest(), "extension": ext or None},
        "analysis": {
            "method": "read-only Python standard-library scan; no codec, player, shell, or external process was invoked",
            "container": container,
            "embedded_indicators": findings,
            "urls_found": urls,
            "urls_note": "Строки URL — только индикаторы; они не открывались и не проверялись в сети.",
        },
        "indicators": indicators,
        "summary": {
            "verdict": verdict,
            "indicator_count": len(indicators),
            "important_limit": "Отсутствие находок НЕ означает, что видео безопасно. Это структурная проверка, не антивирус и не декодер.",
        },
        "recommendations": [
            "Не открывайте подозрительный файл обычным медиаплеером на основной системе; используйте изолированную VM или песочницу.",
            "Проверьте SHA-256 через доверенный источник или корпоративный антивирус; не загружайте приватное видео в публичные сервисы без согласия.",
            "Для более глубокой проверки сравните результат с актуальным антивирусным сканированием и проверкой контейнера специализированным инструментом.",
        ],
    }
