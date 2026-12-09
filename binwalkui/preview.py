"""Fast pure-python pre-analysis: instant feedback before/without binwalk.

This is *not* a replacement for the Rust engine — it is a lightweight "flash scan"
that lets the UI paint results in well under a second on a multi-megabyte image:
magic signatures, entropy curve, compression ratio and a few header inspectors.
"""
from __future__ import annotations

import math
import re
import struct
import zlib
from pathlib import Path

# name, display (RU/EN mixed is fine — the UI is Russian-first), magic, mask
SIGS: list[tuple[str, str, bytes]] = [
    ("squashfs", "SquashFS filesystem", b"hsqs"),
    ("squashfs-big", "SquashFS (big-endian)", b"sqsh"),
    ("cramfs", "CramFS filesystem", b"\x45\x3d\xcd\x28"),
    ("romfs", "ROMFS filesystem", b"-rom1fs-"),
    ("jffs2", "JFFS2 filesystem", b"\x85\x19"),
    ("yaffs2", "YAFFS2 filesystem", b"\x03\x00\x00\x00\x01\x00\x00\x00"),
    ("gzip", "gzip compressed data", b"\x1f\x8b\x08"),
    ("bzip2", "bzip2 compressed data", b"BZh"),
    ("xz", "XZ compressed data", b"\xfd7zXZ\x00"),
    ("lzma", "LZMA compressed data", b"]\x00\x00"),
    ("lz4", "LZ4 frame", b"\x04\x22\x4d\x18"),
    ("zstd", "Zstandard compressed data", b"\x28\xb5\x2f\xfd"),
    ("zip", "Zip archive data", b"PK\x03\x04"),
    ("7zip", "7-Zip archive data", b"7z\xbc\xaf\x27\x1c"),
    ("rar", "RAR archive data", b"Rar!\x1a\x07"),
    ("tar", "POSIX tar archive", b"ustar"),
    ("cpio", "ASCII cpio archive", b"070701"),
    ("cpio-crc", "ASCII cpio archive (crc)", b"070702"),
    ("ar", "Unix ar archive", b"!<arch>\n"),
    ("deb", "Debian binary package", b"!<arch>\ndebian-binary"),
    ("elf", "ELF executable", b"\x7fELF"),
    ("pe", "PE executable", b"MZ"),
    ("mach-o", "Mach-O executable", b"\xcf\xfa\xed\xfe"),
    ("png", "PNG image", b"\x89PNG\r\n\x1a\n"),
    ("jpeg", "JPEG image", b"\xff\xd8\xff"),
    ("gif", "GIF image", b"GIF8"),
    ("bmp", "PC bitmap", b"BM"),
    ("webp", "WebP image", b"RIFF"),
    ("tiff", "TIFF image", b"II*\x00"),
    ("pdf", "PDF document", b"%PDF-"),
    ("sqlite", "SQLite 3 database", b"SQLite format 3\x00"),
    ("iso9660", "ISO 9660 CD-ROM", b"CD001"),
    ("ext", "EXT filesystem", b"\x53\xef"),
    ("fat", "FAT filesystem", b"FAT"),
    ("ntfs", "NTFS filesystem", b"\xebR\x90NTFS"),
    ("btrfs", "BTRFS filesystem", b"_BHRfS_M"),
    ("f2fs", "F2FS filesystem", b"\x10\x20\xf5\xf2"),
    ("erofs", "EROFS filesystem", b"\xe2\xe1\xf5\xe0"),
    ("ubifs", "UBIFS filesystem", b"\x31\x18\x10\x06"),
    ("android-bootimg", "Android boot image", b"ANDROID!"),
    ("android-sparse", "Android sparse image", b"\x3a\xff\x26\xed"),
    ("dtb", "Flattened device tree", b"\xd0\x0d\xfe\xed"),
    ("uboot-uimage", "U-Boot legacy image", b"\x27\x05\x19\x56"),
    ("intel-hex", "Intel HEX", b":10"),
    ("u-boot", "U-Boot bootloader", b"U-Boot "),
    ("lukS", "LUKS encrypted volume", b"LUKS\xba\xbe"),
    ("openssl", "OpenSSL private key", b"-----BEGIN "),
    ("xml", "XML document", b"<?xml "),
    ("html", "HTML document", b"<!DOCTYPE html"),
    ("json", "JSON data", b'{"'),
    ("pem", "PEM certificate", b"-----BEGIN CERTIFICATE"),
    ("dmg", "Apple disk image", b"koly"),
    ("qcow", "QCOW filesystem", b"QFI\xfb"),
    ("vmdk", "VMware VMDK", b"KDMV"),
    ("vdi", "VirtualBox VDI", b"<<< Oracle VM"),
    ("luks2", "LUKS2 header", b"LUKS\xba\xbe\x00\x02"),
    ("lzop", "lzop compressed data", b"\x89LZO\x00\r\n\x1a\n"),
    ("compress", "compress'd data", b"\x1f\x9d"),
    ("zlib", "Zlib compressed data", b"\x78\x9c"),
    ("zlib-b", "Zlib compressed data", b"\x78\xda"),
    ("spinor", "SPI NOR image", b"\x00\x00\x00\x00"),
    ("autel", "Autel firmware header", b"\x00\x05\x0e\x00"),
    ("arj", "ARJ archive", b"\x60\xea"),
    ("cab", "Microsoft CAB", b"MSCF"),
    ("chm", "MS Compiled HTML", b"ITSF"),
    ("djvu", "DjVu document", b"AT&TFORM"),
    ("flac", "FLAC audio", b"fLaC"),
    ("ogg", "Ogg audio", b"OggS"),
    ("mp3", "MPEG audio", b"ID3"),
    ("wav", "WAVE audio", b"WAVE"),
    ("mp4", "ISO Media (MP4)", b"ftyp"),
    ("mpeg-ts", "MPEG transport stream", b"G\x40\x00"),
    ("java-class", "Java class", b"\xca\xfe\xba\xbe"),
    ("dex", "Dalvik dex", b"dex\n"),
    ("wasm", "WebAssembly", b"\x00asm"),
    ("lz4-legacy", "LZ4 legacy", b"\x02\x21\x4c\x18"),
    ("kasumi", "Kasumi encrypted", b"KASUMI"),
    ("tp-link", "TP-Link firmware header", b"\x01\x00\x00\x00\x00\x00\x00\x00"),
    ("dlink", "D-Link firmware header", b"\x00\x00\x00\x00\x00\x00\x00\x00"),
    ("uimage2", "U-Boot FIT image", b"\xd0\x0d\xfe\xed"),
]

# Drop pure-noise entries that match every file (all-zero), they only confuse.
SIGS = [s for s in SIGS if s[0] not in {"spinor", "tp-link", "dlink"}]

SIG_MAP = {name: desc for name, desc, _ in SIGS}


def entropy_blocks(data: bytes, count: int = 2048) -> list[dict]:
    n = len(data)
    if n == 0:
        return []
    block = max(1, n // count)
    blocks: list[dict] = []
    # subsample very large blocks for speed
    for start in range(0, n, block):
        chunk = data[start : start + block]
        if len(chunk) < 64 and blocks:
            break
        step = max(1, len(chunk) // 4096)
        sample = chunk[::step]
        counts = [0] * 256
        for byte in sample:
            counts[byte] += 1
        total = len(sample) or 1
        ent = 0.0
        for c in counts:
            if c:
                p = c / total
                ent -= p * math.log2(p)
        blocks.append({"start": start, "end": start + len(chunk), "entropy": round(ent, 3)})
    return blocks


URL_RE = re.compile(rb"(?:https?|ftp)://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]{4,120}")
VER_RE = re.compile(rb"(?:Linux version|BusyBox v|OpenWrt|Dropbear|uClibc|glibc)\s?[^\x00\n]{0,70}")
PRINTABLE = re.compile(rb"[ -~]{6,}")
MODEL_RE = re.compile(rb"(?:DIR-\d{3,4}[A-Z]*|TL-[A-Z0-9]{4,}|RT-[A-Z0-9]{3,}|Archer [A-Z0-9]{2,}|HG\d{3,}|HG8245H)")


def _strings(data: bytes, limit: int = 24) -> list[str]:
    out: list[str] = []
    for m in PRINTABLE.finditer(data[: 8 * 1024 * 1024]):
        s = m.group().decode("latin-1").strip()
        if len(s) >= 6 and not s.isdigit():
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _header_report(path: Path, data: bytes) -> dict:
    info: dict = {}
    try:
        if data[:4] == b"hsqs":
            major, minor = data[28], data[29]
            info["filesystem"] = f"SquashFS v{major}.{minor}"
        if data[:4] in (b"\x27\x05\x19\x56",):
            size = struct.unpack(">I", data[12:16])[0]
            info["payload"] = f"U-Boot: payload {size} B"
        if data[:2] == b"\x1f\x8b":
            flags = data[3]
            if flags & 0x08 and len(data) > 12:
                name = data[10:80].split(b"\x00")[0].decode("latin-1", "replace")
                if name:
                    info["original_name"] = name
            info["ratio_hint"] = "gzip"
        if data[:4] == b"PK\x03\x04":
            info["format"] = "Zip"
    except Exception:
        pass
    return info


def _zip_entries(data: bytes) -> int:
    return data.count(b"PK\x03\x04")


def flash_scan(path: Path, limit_mb: int = 256) -> dict:
    """Run the quick scan. Returns a JSON-friendly dict."""
    path = Path(path)
    size = path.stat().st_size
    read_cap = min(size, limit_mb * 1024 * 1024)
    with path.open("rb") as fh:
        data = fh.read(read_cap)

    # --- magic signatures, one pass per signature over a memoryview -------------
    hits: list[dict] = []
    mv = memoryview(data)
    names_seen: dict[str, int] = {}
    for name, desc, magic in SIGS:
        start = 0
        found = 0
        while found < 64:
            idx = mv.obj.find(magic, start)
            if idx < 0:
                break
            if name in ("fat", "ext", "zlib", "webp", "mp4", "mpeg-ts", "tiff", "ar", "mz", "pe"):
                # low-confidence strutures: cap them hard
                if found >= 4:
                    break
            hits.append(
                {
                    "name": name,
                    "description": desc,
                    "offset": idx,
                    "size": 0,
                    "confidence": 250 if name in {"squashfs", "gzip", "zip", "elf", "jpeg", "png", "cramfs", "romfs", "xz", "bzip2"} else 128,
                }
            )
            names_seen[name] = names_seen.get(name, 0) + 1
            start = idx + max(1, len(magic))
            found += 1

    hits.sort(key=lambda h: h["offset"])

    blocks = entropy_blocks(data)
    avg_entropy = round(sum(b["entropy"] for b in blocks) / len(blocks), 3) if blocks else 0.0
    high = sum(1 for b in blocks if b["entropy"] > 7.2)
    low = sum(1 for b in blocks if b["entropy"] < 1.0)

    urls: list[str] = []
    seen = set()
    for m in URL_RE.finditer(data):
        s = m.group().decode("latin-1")
        if s not in seen:
            seen.add(s)
            urls.append(s)
        if len(urls) >= 12:
            break

    versions = []
    for m in VER_RE.finditer(data):
        s = m.group().decode("latin-1", "replace").strip()
        if s not in versions:
            versions.append(s)
        if len(versions) >= 8:
            break

    models = []
    for m in MODEL_RE.finditer(data):
        s = m.group().decode("latin-1", "replace")
        if s not in models:
            models.append(s)
        if len(models) >= 8:
            break

    strings = _strings(data)
    header = _header_report(path, data)
    if names_seen.get("zip"):
        header["zip_entries"] = _zip_entries(data)
    if names_seen.get("png"):
        try:
            w, h = struct.unpack(">II", data[16:24])
            header["png"] = f"{w}×{h}"
        except Exception:
            pass

    crc32 = 0
    try:
        crc32 = zlib.crc32(data[: 16 * 1024 * 1024]) & 0xFFFFFFFF
    except Exception:
        pass

    top = sorted(names_seen.items(), key=lambda kv: (-kv[1], kv[0]))[:8]

    # plausible structure extents for the offset ruler
    items = []
    for i, h in enumerate(hits):
        nxt = size
        for later in hits[i + 1 :]:
            if later["offset"] > h["offset"]:
                nxt = later["offset"]
                break
        extent = nxt - h["offset"] if nxt > h["offset"] else 0
        items.append({**h, "extent": max(0, min(extent, size - h["offset"]))})

    return {
        "size": size,
        "scanned": read_cap,
        "truncated": read_cap < size,
        "hits": items[:400],
        "count": len(items),
        "unique": len(names_seen),
        "names": names_seen,
        "top": [{"name": n, "count": c} for n, c in top],
        "entropy": blocks,
        "entropy_avg": avg_entropy,
        "entropy_high": high,
        "entropy_low": low,
        "compressed_pct": round(100 * high / len(blocks), 1) if blocks else 0,
        "urls": urls,
        "versions": versions[:6],
        "models": models,
        "strings": strings,
        "header": header,
        "crc32": f"{crc32:08x}",
        "sha_preview": None,
    }
