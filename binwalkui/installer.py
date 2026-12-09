"""Guided, consent-based environment setup.

Nothing here runs on its own: the UI shows the exact commands, the user presses
the button. Every step streams its output back so the process is transparent.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import urlopen
from pathlib import Path

from . import engine, store

REPO_ROOT = Path(__file__).resolve().parent.parent

EXTRACT_TOOLS = {
    "squashfs-tools": ["unsquashfs", "mksquashfs"],
    "p7zip-full": ["7z", "7za", "7zr"],
    "unzip": ["unzip"],
    "unrar-free": ["unrar", "unar"],
    "mtd-utils": ["ubireader", "ubinfo"],
    "e2fsprogs": ["debugfs", "dumpe2fs"],
    "device-tree-compiler": ["dtc"],
    "cabextract": ["cabextract"],
    "lzop": ["lzop"],
    "zstd": ["zstd"],
    "xz-utils": ["xz"],
    "bzip2": ["bzip2"],
    "gzip": ["gzip"],
    "tar": ["tar"],
    "cpio": ["cpio"],
    "binutils": ["objdump", "readelf"],
    "file": ["file"],
    "liblzma-dev": [],
    "liblz4-tool": ["lz4"],
}

STATE = {
    "running": False,
    "started": 0,
    "finished": 0,
    "status": "idle",  # idle | running | done | failed
    "events": [],
    "step": "",
}
_LOCK = threading.Lock()


def _emit(kind: str, text: str, **extra) -> None:
    with _LOCK:
        STATE["events"].append({"t": store.now_ms(), "kind": kind, "text": text, **extra})


def _pm() -> str | None:
    for cand in ("apt-get", "dnf", "pacman", "zypper", "apk", "brew", "winget", "choco", "scoop"):
        if shutil.which(cand):
            return cand
    return None


def _sudo_prefix() -> list[str]:
    if os.name == "nt":
        return []
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return []
    if shutil.which("sudo"):
        return ["sudo", "-n"]
    return []


def _rustup_target() -> str:
    """Rust's official rustup-init target for the current Windows architecture."""
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        arch = "aarch64"
    elif machine in ("x86", "i386", "i686"):
        arch = "i686"
    else:
        arch = "x86_64"
    return f"{arch}-pc-windows-msvc"


def _windows_rustup_manual_command() -> str:
    target = _rustup_target()
    url = f"https://static.rust-lang.org/rustup/dist/{target}/rustup-init.exe"
    return (
        "$p=Join-Path $env:TEMP 'rustup-init.exe'; "
        f"Invoke-WebRequest -UseBasicParsing -Uri '{url}' -OutFile $p; "
        "& $p -y --default-toolchain stable --profile minimal"
    )


def _install_cmd(pm: str, packages: list[str]) -> list[str] | None:
    sudo = _sudo_prefix()
    table = {
        "apt-get": sudo + ["apt-get", "install", "-y", "--no-install-recommends", *packages],
        "dnf": sudo + ["dnf", "install", "-y", *packages],
        "pacman": sudo + ["pacman", "-S", "--noconfirm", "--needed", *packages],
        "zypper": sudo + ["zypper", "--non-interactive", "install", *packages],
        "apk": sudo + ["apk", "add", "--no-cache", *packages],
        "brew": ["brew", "install", *packages],
        "winget": ["winget", "install", "--accept-source-agreements", "--accept-package-agreements", *packages],
        "choco": ["choco", "install", "-y", *[p for p in packages if ":" not in p]],
        "scoop": ["scoop", "install", *packages],
    }
    return table.get(pm)


def environment() -> dict:
    info = store.platform_info()
    pm = _pm()
    tools = {}
    for pkg, bins in EXTRACT_TOOLS.items():
        tools[pkg] = {b: bool(shutil.which(b)) for b in bins} if bins else {}
    present = [p for p, b in tools.items() if b and all(b.values())]
    missing = [p for p, b in tools.items() if b and not all(b.values())]
    bw = engine.find_binwalk()
    rust = {
        "cargo": bool(shutil.which("cargo")),
        "rustc": bool(shutil.which("rustc")),
        "rustup": bool(shutil.which("rustup")),
    }
    return {
        "platform": info,
        "package_manager": pm,
        "sudo": bool(shutil.which("sudo")) or (hasattr(os, "geteuid") and os.geteuid() == 0),
        "binwalk": bw,
        "rust": rust,
        "tools_present": present,
        "tools_missing": missing,
        "repo": str(REPO_ROOT),
        "free_space": store.free_space(),
        "data_dir": str(store.data_dir()),
    }


def plan(kind: str = "all") -> dict:
    """Build a human-readable, copy-pastable plan."""
    env = environment()
    pm = env["package_manager"]
    steps: list[dict] = []
    notes: list[str] = []

    if kind in ("all", "binwalk"):
        if env["binwalk"]["ok"]:
            notes.append(f"Binwalk уже найден: {env['binwalk']['path']} (v{env['binwalk']['version']})")
        else:
            if not env["rust"]["cargo"]:
                if sys.platform.startswith("linux") or sys.platform == "darwin":
                    steps.append(
                        {
                            "id": "rustup",
                            "title": "Установить Rust (rustup)",
                            "detail": "Компилятор нужен, чтобы собрать Binwalk v3.",
                            "cmd": "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal",
                            "shell": True,
                        }
                    )
                elif sys.platform.startswith("win"):
                    has_winget = bool(shutil.which("winget"))
                    steps.append(
                        {
                            "id": "rustup",
                            "title": "Установить Rust (rustup)",
                            "detail": (
                                "Установка через winget; если он недоступен, BinwalkUI скачает официальный rustup-init.exe."
                                if has_winget else
                                "winget не найден — официальный rustup-init.exe будет скачан напрямую после подтверждения."
                            ),
                            "cmd": (
                                "winget install -e --id Rustlang.Rustup --accept-source-agreements --accept-package-agreements"
                                if has_winget else _windows_rustup_manual_command()
                            ),
                            "shell": True,
                        }
                    )
            steps.append(
                {
                    "id": "cargo-build",
                    "title": "Собрать Binwalk из этого репозитория",
                    "detail": "Безопасная сборка без необязательного Kaleido/PNG-компонента.",
                    "cmd": "cargo build --release --no-default-features --manifest-path " + str(REPO_ROOT / "Cargo.toml"),
                    "shell": True,
                    "workdir": str(REPO_ROOT),
                }
            )
            notes.append("Сборка из локального репозитория гарантирует версию v3 (в apt/dnf обычно лежит старая v2 на Python).")
            if sys.platform.startswith("win") and not shutil.which("link.exe"):
                notes.append("Для Windows target MSVC нужен linker link.exe: установите Visual Studio Build Tools с workload «Desktop development with C++» и Windows 10/11 SDK, затем перезапустите BinwalkUI.")

        if pm:
            pkgs = ["squashfs-tools", "p7zip-full", "unzip", "mtd-utils", "e2fsprogs",
                    "device-tree-compiler", "cabextract", "lzop", "zstd", "xz-utils",
                    "bzip2", "cpio", "binutils", "file"]
            if pm == "apt-get":
                cmd = "sudo apt-get install -y --no-install-recommends " + " ".join(pkgs)
            elif pm == "dnf":
                cmd = "sudo dnf install -y squashfs-tools p7zip unzip mtd-utils e2fsprogs dtc cabextract lzop zstd xz bzip2 cpio binutils file"
            elif pm == "pacman":
                cmd = "sudo pacman -S --needed --noconfirm squashfs-tools p7zip unzip mtd-utils e2fsprogs dtc cabextract lzop zstd xz bzip2 cpio binutils file"
            elif pm == "brew":
                cmd = "brew install squashfs sevenzip unrar dtc lzop zstd xz bzip2 cpio binutils"
            elif pm == "winget":
                cmd = _install_cmd(pm, ["7zip.7zip"]) or ""
                notes.append("В Windows пакетный менеджер предлагает только 7-Zip; остальные распаковщики устанавливаются отдельно.")
            elif pm in ("choco", "scoop"):
                cmd = _install_cmd(pm, ["7zip"]) or ""
                notes.append("Для Windows автоматически ставится 7-Zip; системные экстракторы добавляются отдельно.")
            else:
                cmd = _install_cmd(pm, ["squashfs-tools", "7zip", "unzip"]) or ""
            steps.append(
                {
                    "id": "extract-tools",
                    "title": "Утилиты для распаковки",
                    "detail": "unsquashfs, 7z, cpio, dtc и другие — нужны для извлечения содержимого.",
                    "cmd": cmd,
                    "shell": True,
                    "optional": True,
                }
            )
    if kind in ("all", "tools"):
        if not steps:
            steps.append(
                {
                    "id": "extract-tools",
                    "title": "Утилиты для распаковки",
                    "detail": "Проверьте список отсутствующих инструментов ниже.",
                    "cmd": "",
                    "shell": True,
                    "optional": True,
                }
            )

    return {"env": env, "steps": steps, "notes": notes}


def _download_and_run_windows_rustup(env: dict) -> int:
    """Fallback when WinGet is missing/broken; only called after user approval."""
    target = _rustup_target()
    url = f"https://static.rust-lang.org/rustup/dist/{target}/rustup-init.exe"
    _emit("info", f"winget недоступен; загружаю официальный установщик Rust для {target}")
    _emit("cmd", f"download {url}")
    try:
        with tempfile.TemporaryDirectory(prefix="binwalkui-rustup-") as temp_dir:
            installer = Path(temp_dir) / "rustup-init.exe"
            with urlopen(url, timeout=30) as response, installer.open("wb") as out:
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    out.write(chunk)
            if not installer.exists() or installer.stat().st_size < 1024 * 1024:
                _emit("error", "Загруженный rustup-init.exe неполный или слишком маленький; повторите попытку.")
                return 1
            _emit("ok", f"Установщик загружен ({installer.stat().st_size // 1024} KiB)")
            return _stream(
                [str(installer), "-y", "--default-toolchain", "stable", "--profile", "minimal"],
                env=env,
            )
    except Exception as exc:
        _emit("error", f"Не удалось скачать/запустить официальный rustup-init.exe: {exc}")
        _emit("info", "Проверьте подключение к сети или используйте показанную PowerShell-команду вручную.")
        return 1


def _stream(cmd: list[str], cwd: str | None = None, env: dict | None = None) -> int:
    _emit("cmd", " ".join(cmd))
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )
    except Exception as exc:
        _emit("error", f"{exc}")
        return 127
    if proc.stdout is not None:
        for line in iter(proc.stdout.readline, ""):
            _emit("line", line.rstrip())
    return proc.wait()


def run_step(step_id: str) -> None:
    global STATE
    with _LOCK:
        if STATE["running"]:
            return
        STATE.update({"running": True, "status": "running", "events": [], "step": step_id,
                      "started": store.now_ms(), "finished": 0})
    _emit("info", f"Шаг: {step_id}")

    env = dict(os.environ)
    cargo_bin = Path.home() / ".cargo" / "bin"
    env["PATH"] = str(cargo_bin) + os.pathsep + env.get("PATH", "")
    env.setdefault("RUSTUP_INIT_SKIP_PATH_CHECK", "yes")

    code = 1
    try:
        if step_id == "rustup":
            if sys.platform.startswith("win"):
                winget = shutil.which("winget")
                if winget:
                    code = _stream([winget, "install", "-e", "--id", "Rustlang.Rustup",
                                    "--accept-source-agreements", "--accept-package-agreements"], env=env)
                    if code == 127:
                        _emit("warn", "winget найден, но Windows не смог его запустить; переключаюсь на официальный установщик Rust.")
                        code = _download_and_run_windows_rustup(env)
                else:
                    code = _download_and_run_windows_rustup(env)
                if code == 0 and cargo_bin.is_dir():
                    os.environ["PATH"] = str(cargo_bin) + os.pathsep + os.environ.get("PATH", "")
                    env["PATH"] = str(cargo_bin) + os.pathsep + env.get("PATH", "")
            else:
                curl = shutil.which("curl") or shutil.which("wget")
                if not curl:
                    _emit("error", "curl/wget не найден — установите Rust вручную с https://rustup.rs")
                    code = 127
                else:
                    code = _stream(
                        ["sh", "-c",
                         "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal"],
                        env=env,
                    )
            if code == 0 and cargo_bin.is_dir():
                os.environ["PATH"] = str(cargo_bin) + os.pathsep + os.environ.get("PATH", "")
        elif step_id == "cargo-build":
            cargo = shutil.which("cargo") or (str(cargo_bin / "cargo") if (cargo_bin / "cargo").exists() else None)
            if not cargo:
                _emit("error", "cargo не найден. Сначала выполните шаг «Установить Rust».")
                code = 127
            else:
                cargo = str(cargo)
                code = _stream(
                    [cargo, "build", "--release", "--no-default-features"],
                    cwd=str(REPO_ROOT),
                    env=env,
                )
                if code == 0:
                    target = REPO_ROOT / "target" / "release" / "binwalk"
                    dest = store.local_bin_dir() / ("binwalk.exe" if os.name == "nt" else "binwalk")
                    src = target.with_suffix(".exe") if os.name == "nt" else target
                    if src.exists():
                        shutil.copy2(src, dest)
                        dest.chmod(0o755)
                        _emit("ok", f"binwalk установлен в {dest}")
                    else:
                        _emit("warn", "Сборка прошла, но бинарник не найден в target/release")
        elif step_id == "cargo-install":
            cargo = shutil.which("cargo") or (str(cargo_bin / "cargo") if (cargo_bin / "cargo").exists() else None)
            if not cargo:
                _emit("error", "cargo не найден. Сначала выполните шаг «Установить Rust».")
                code = 127
            else:
                code = _stream([str(cargo), "install", "binwalk", "--locked"], env=env)
        elif step_id == "extract-tools":
            pm = _pm()
            if not pm:
                _emit("error", "Не найден пакетный менеджер. Установите утилиты вручную.")
                code = 127
            else:
                if sys.platform.startswith("linux"):
                    pkgs = ["squashfs-tools", "p7zip-full", "unzip", "mtd-utils", "e2fsprogs",
                            "device-tree-compiler", "cabextract", "lzop", "zstd", "xz-utils",
                            "bzip2", "cpio", "binutils", "file"]
                elif pm == "winget":
                    pkgs = ["7zip.7zip"]
                elif pm in ("choco", "scoop"):
                    pkgs = ["7zip"]
                elif pm == "brew":
                    pkgs = ["squashfs", "sevenzip", "unrar", "dtc", "lzop", "zstd", "xz", "bzip2", "cpio", "binutils"]
                else:
                    pkgs = ["squashfs", "sevenzip", "unzip", "lzop", "zstd", "xz", "bzip2", "cpio", "binutils"]
                cmd = _install_cmd(pm, pkgs)
                code = _stream(cmd, env=env) if cmd else 127
        else:
            _emit("error", f"Неизвестный шаг: {step_id}")
            code = 2
    except Exception as exc:
        _emit("error", str(exc))
        code = 1

    with _LOCK:
        STATE.update({
            "running": False,
            "status": "done" if code == 0 else "failed",
            "finished": store.now_ms(),
        })
    _emit("exit", f"exit {code}", code=code)


def start(step_id: str) -> bool:
    with _LOCK:
        if STATE["running"]:
            return False
    threading.Thread(target=run_step, args=(step_id,), daemon=True).start()
    return True


def snapshot(cursor: int = 0) -> dict:
    with _LOCK:
        return {
            "status": STATE["status"],
            "running": STATE["running"],
            "step": STATE["step"],
            "events": STATE["events"][cursor:],
            "cursor": len(STATE["events"]),
        }
