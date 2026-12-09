#!/usr/bin/env python3
"""BinwalkUI launcher — self-contained bootstrap.

Runs on a bare Python 3.9+ (no third-party packages required). On first start it
creates a private virtual environment next to the user's data directory, installs
the pinned web stack into it, then starts the local server and opens the browser.

    ./start.sh                 # Linux / macOS
    start.bat                  # Windows
    python3 -m binwalkui.launcher
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
import venv
import webbrowser
from pathlib import Path

MIN_PY = (3, 9)
REQUIREMENTS = [
    "fastapi>=0.115,<1.0",
    "uvicorn>=0.30,<1.0",
    "python-multipart>=0.0.9",
]
PKG_DIR = Path(__file__).resolve().parent
ROOT = PKG_DIR.parent


# ------------------------------------------------------------------ colours ---
class C:
    R = "\033[0m"
    DIM = "\033[2m"
    B = "\033[1m"
    CYAN = "\033[38;5;80m"
    PINK = "\033[38;5;211m"
    LIME = "\033[38;5;156m"
    RED = "\033[38;5;203m"


def _color(code: str, text: str) -> str:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return text
    return f"{code}{text}{C.R}"


def say(msg: str, level: str = "info") -> None:
    tag = {
        "info": _color(C.CYAN, "  │ "),
        "ok": _color(C.LIME, "  ✓ "),
        "warn": _color(C.PINK, "  ! "),
        "err": _color(C.RED, "  ✗ "),
        "step": _color(C.PINK, "  ▸ "),
    }.get(level, "  │ ")
    print(tag + msg, flush=True)


BANNER = r"""
   _     _                        _ _    _   _ ___
  | |__ (_)_ __ __      ____ _| | | _| | | |_ _|
  | '_ \| | '_ \\ \ /\ / / _` | | |/ _` | | || |
  | |_) | | | | \ V  V / (_| | | | (_| | | || |
  |_.__/|_|_| |_|\_/\_/ \__,_|_|_|\__,_|_|_|___|
"""


def banner() -> None:
    if sys.stdout.isatty() and not os.environ.get("NO_COLOR"):
        print(_color(C.PINK, BANNER))
        print(_color(C.DIM, "   firmware analysis, dressed for the occasion — v1.0\n"))
    else:
        print("BinwalkUI v1.0")


# --------------------------------------------------------------------- venv ---
def venv_dir() -> Path:
    env = os.environ.get("BINWALKUI_VENV")
    if env:
        return Path(env).expanduser()
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "binwalkui" / "venv"


def venv_python(venv: Path) -> Path:
    if sys.platform.startswith("win"):
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def deps_ready(py: Path) -> bool:
    code = (
        "import fastapi, uvicorn, multipart;"
        "print(fastapi.__version__, uvicorn.__version__)"
    )
    try:
        out = subprocess.run([str(py), "-c", code], capture_output=True, text=True, timeout=90)
        return out.returncode == 0
    except Exception:
        return False


def ensure_venv() -> Path:
    env_dir = venv_dir()
    py = venv_python(env_dir)
    if not py.exists():
        say(f"создаю изолированное окружение → {env_dir}", "step")
        try:
            venv.create(env_dir, with_pip=True, clear=False, symlinks=sys.platform != "win32")
        except Exception as exc:
            say(f"venv не создался ({exc}); пробую системный Python", "warn")
            return Path(sys.executable)
        py = venv_python(env_dir)

    if deps_ready(py):
        say("зависимости на месте", "ok")
        return py

    say("доустанавливаю зависимости (один раз, ~30 секунд)", "step")
    args = [str(py), "-m", "pip", "install", "--upgrade", "--disable-pip-version-check",
            "--no-input", *REQUIREMENTS]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=1200)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-14:]
        say("pip не смог поставить пакеты:", "warn")
        for line in tail:
            print(_color(C.DIM, "    " + line))
        say("падаю обратно на системный Python", "warn")
        return Path(sys.executable)

    if deps_ready(py):
        say("готово", "ok")
        return py
    return Path(sys.executable)


# ------------------------------------------------------------------- network ---
def free_port(preferred: int = 8777) -> int:
    for port in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("0.0.0.0", port))
                return s.getsockname()[1]
        except OSError:
            continue
    return 8777


def open_when_ready(port: int, host: str) -> None:
    url = f"http://localhost:{port}"
    for _ in range(120):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.25)
    if not os.environ.get("BINWALKUI_NO_BROWSER"):
        try:
            webbrowser.open(url)
        except Exception:
            pass


def main() -> int:
    if sys.version_info < MIN_PY:
        print(f"Нужен Python {MIN_PY[0]}.{MIN_PY[1]}+, найден {sys.version.split()[0]}")
        return 1

    banner()
    py = ensure_venv()

    host = os.environ.get("BINWALKUI_HOST", "127.0.0.1")
    port = int(os.environ.get("BINWALKUI_PORT") or free_port())
    dev = os.environ.get("BINWALKUI_DEV") == "1"

    env_note = "dev-режим" if dev else "production-режим"
    say(f"движок: {py}", "ok")
    say(f"слушаю http://{host}:{port}  ({env_note})", "ok")
    say("закройте это окно, чтобы остановить сервер", "warn")

    threading.Thread(target=open_when_ready, args=(port, host), daemon=True).start()

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("PYTHONUNBUFFERED", "1")
    cmd = [
        str(py), "-m", "uvicorn", "binwalkui.app:app",
        "--host", host, "--port", str(port), "--log-level", "warning",
    ]
    if dev:
        cmd.append("--reload")
    try:
        return subprocess.call(cmd, cwd=str(ROOT), env=env)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
