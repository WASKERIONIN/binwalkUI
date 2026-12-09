"""Local workspace + settings storage. Everything stays on the user's machine."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import sys
import threading
import time
from pathlib import Path

APP_NAME = "binwalkui"
_LOCK = threading.Lock()


def _home() -> Path:
    return Path.home()


def data_dir() -> Path:
    """User data directory (uploads, jobs, extracted files)."""
    env = os.environ.get("BINWALKUI_DATA")
    if env:
        p = Path(env).expanduser()
    elif sys.platform == "darwin":
        p = _home() / "Library" / "Application Support" / APP_NAME
    elif sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(_home() / "AppData" / "Local")
        p = Path(base) / APP_NAME
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(_home() / ".local" / "share")
        p = Path(base) / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def config_dir() -> Path:
    env = os.environ.get("BINWALKUI_CONFIG")
    if env:
        p = Path(env).expanduser()
    elif sys.platform == "darwin":
        p = _home() / "Library" / "Application Support" / APP_NAME
    elif sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or str(_home() / "AppData" / "Roaming")
        p = Path(base) / APP_NAME
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(_home() / ".config")
        p = Path(base) / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def uploads_dir() -> Path:
    p = data_dir() / "uploads"
    p.mkdir(parents=True, exist_ok=True)
    return p


def jobs_dir() -> Path:
    p = data_dir() / "jobs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def local_bin_dir() -> Path:
    p = data_dir() / "bin"
    p.mkdir(parents=True, exist_ok=True)
    return p


SETTINGS_FILE = "settings.json"
HISTORY_FILE = "history.json"

DEFAULT_SETTINGS = {
    "theme": "yorunoyume",
    "reduced_motion": False,
    "auto_extract": False,
    "recursive": False,
    "carve": False,
    "search_all": False,
    "threads": 0,
    "last_directory": "extractions",
}


def _read_json(path: Path, default):
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _write_json(path: Path, payload) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    tmp.replace(path)


def load_settings() -> dict:
    with _LOCK:
        data = _read_json(config_dir() / SETTINGS_FILE, {})
    merged = dict(DEFAULT_SETTINGS)
    if isinstance(data, dict):
        merged.update({k: v for k, v in data.items() if k in DEFAULT_SETTINGS})
    return merged


def save_settings(patch: dict) -> dict:
    with _LOCK:
        current = _read_json(config_dir() / SETTINGS_FILE, {})
        if not isinstance(current, dict):
            current = {}
        for key, value in patch.items():
            if key in DEFAULT_SETTINGS:
                current[key] = value
        _write_json(config_dir() / SETTINGS_FILE, current)
    return load_settings()


def load_history() -> list:
    with _LOCK:
        data = _read_json(config_dir() / HISTORY_FILE, [])
    return data if isinstance(data, list) else []


def push_history(entry: dict, limit: int = 40) -> None:
    with _LOCK:
        data = _read_json(config_dir() / HISTORY_FILE, [])
        if not isinstance(data, list):
            data = []
        data = [e for e in data if e.get("id") != entry.get("id")]
        data.insert(0, entry)
        _write_json(config_dir() / HISTORY_FILE, data[:limit])


def free_space(path: Path | None = None) -> int:
    try:
        return shutil.disk_usage(path or data_dir()).free
    except Exception:
        return 0


_SAFE = re.compile(r"[^A-Za-z0-9._\-\u0400-\u04ff ()\[\]#+]+")


def safe_name(name: str, fallback: str = "firmware.bin") -> str:
    name = (name or "").replace("\\", "/").split("/")[-1].strip()
    name = _SAFE.sub("_", name)[:120].strip(" .")
    if not name:
        name = fallback
    return name


def platform_info() -> dict:
    return {
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "platform_label": {
            "Darwin": "macOS",
            "Windows": "Windows",
            "Linux": "Linux",
        }.get(platform.system(), platform.system()),
    }


def human_size(num: int | float | None) -> str:
    if not num:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(num)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024
    return f"{num} B"


def now_ms() -> int:
    return int(time.time() * 1000)
