"""Helpers: find binwalk, run it as a job, stream its JSON log as events."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from . import store

REPO_ROOT = Path(__file__).resolve().parent.parent
CANDIDATE_ENV = ("BINWALKUI_BINWALK", "BINWALK_PATH")


def find_binwalk() -> dict:
    """Return {"path", "version", "source"} for the best available binwalk."""
    candidates: list[tuple[str, str]] = []
    for env in CANDIDATE_ENV:
        if os.environ.get(env):
            candidates.append((os.environ[env], "env"))
    which = shutil.which("binwalk")
    if which:
        candidates.append((which, "PATH"))
    local = store.local_bin_dir() / ("binwalk.exe" if os.name == "nt" else "binwalk")
    if local.exists():
        candidates.append((str(local), "managed"))
    for rel, label in (
        ("target/release/binwalk", "repo(release)"),
        ("target/debug/binwalk", "repo(debug)"),
    ):
        p = REPO_ROOT / rel
        if p.exists():
            candidates.append((str(p), label))

    for path, source in candidates:
        try:
            if not Path(path).exists():
                continue
            out = subprocess.run(
                [path, "--version"],
                capture_output=True,
                text=True,
                timeout=20,
            )
            text = (out.stdout or out.stderr or "").strip()
            version = text.split()[-1] if text else "?"
            return {"path": path, "version": version, "source": source, "ok": True}
        except Exception:
            continue
    return {"ok": False, "path": None, "version": None, "source": None}


# ---------------------------------------------------------------- JSON log ---

def _iter_json_objects(path: Path):
    """Incrementally yield top-level objects from a partially written JSON array."""
    buf = ""
    target = -1  # index of first unconsumed char
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            while True:
                chunk = fh.read(65536)
                if chunk:
                    buf += chunk
                # trim already-consumed prefix
                if target > 0:
                    buf = buf[target:]
                    target = -1
                # find next object start
                start = buf.find("{")
                if start >= 0:
                    depth, in_str, esc = 0, False, False
                    for i in range(start, len(buf)):
                        ch = buf[i]
                        if in_str:
                            if esc:
                                esc = False
                            elif ch == "\\":
                                esc = True
                            elif ch == '"':
                                in_str = False
                            continue
                        if ch == '"':
                            in_str = True
                        elif ch == "{":
                            depth += 1
                        elif ch == "}":
                            depth -= 1
                            if depth == 0:
                                raw = buf[start : i + 1]
                                try:
                                    yield json.loads(raw)
                                except Exception:
                                    pass
                                target = i + 1
                                break
                    else:
                        if not chunk:
                            return
                        time.sleep(0.15)
                        continue
                    continue
                if not chunk:
                    return
                time.sleep(0.15)
    except FileNotFoundError:
        return


def summarize(results: list[dict], file_size: int) -> dict:
    """Turn raw binwalk results into something a UI can draw."""
    sigs: list[dict] = []
    extractions: dict[str, dict] = {}
    for entry in results:
        if not isinstance(entry, dict) or "Analysis" not in entry:
            continue
        block = entry.get("Analysis") or {}
        for item in block.get("file_map") or []:
            sigs.append(item)
        for key, val in (block.get("extractions") or {}).items():
            extractions[str(key)] = val

    sigs.sort(key=lambda s: s.get("offset", 0))
    names: dict[str, int] = {}
    for s in sigs:
        names[s.get("name") or "unknown"] = names.get(s.get("name") or "unknown", 0) + 1

    # Estimated extents for the structure map: unknown sizes run to the next offset.
    map_items = []
    for idx, s in enumerate(sigs):
        offset = int(s.get("offset") or 0)
        size = int(s.get("size") or 0)
        nxt = file_size
        for later in sigs[idx + 1 :]:
            if int(later.get("offset") or 0) > offset:
                nxt = int(later.get("offset") or 0)
                break
        extent = size if size > 0 else max(0, nxt - offset)
        if size <= 0:
            extent = min(extent, 512 * 1024) or 0
        ext = extractions.get(str(s.get("id")), {})
        map_items.append(
            {
                "offset": offset,
                "size": size,
                "extent": max(0, min(extent, max(0, file_size - offset))),
                "name": s.get("name") or "unknown",
                "description": s.get("description") or "",
                "confidence": int(s.get("confidence") or 0),
                "extracted": bool(ext.get("success")),
                "output": ext.get("output_directory") or "",
                "id": s.get("id") or f"{offset}-{idx}",
            }
        )

    top = sorted(names.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
    return {
        "count": len(sigs),
        "unique": len(names),
        "names": names,
        "top": [{"name": n, "count": c} for n, c in top],
        "items": map_items,
        "extracted": sum(1 for m in map_items if m["extracted"]),
    }


# --------------------------------------------------------------------- job ---

class Job:
    def __init__(self, job_id: str, file_path: Path, display_name: str, size: int,
                 options: dict, cmd: list[str], cwd: Path):
        self.id = job_id
        self.file_path = Path(file_path)
        self.display_name = display_name
        self.size = size
        self.options = options
        self.cmd = cmd
        self.cwd = Path(cwd)
        self.status = "queued"
        self.created = store.now_ms()
        self.started = 0
        self.finished = 0
        self.exit_code: int | None = None
        self.events: list[dict] = []
        self.results: list[dict] = []
        self.summary: dict | None = None
        self.entropy: list[dict] = []
        self.preview: dict | None = None
        self.error: str | None = None
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._cancel = threading.Event()

    # -- events ------------------------------------------------------------
    def emit(self, event: dict) -> None:
        event = {"t": store.now_ms(), **event}
        with self._lock:
            self.events.append(event)

    def events_since(self, cursor: int) -> tuple[list[dict], int]:
        with self._lock:
            return self.events[cursor:], len(self.events)

    def public(self) -> dict:
        return {
            "id": self.id,
            "name": self.display_name,
            "path": str(self.file_path),
            "size": self.size,
            "status": self.status,
            "created": self.created,
            "started": self.started,
            "finished": self.finished,
            "exit_code": self.exit_code,
            "options": self.options,
            "cmd": self.cmd,
            "summary": self.summary,
            "error": self.error,
            "cwd": str(self.cwd),
        }

    def cancel(self) -> None:
        self._cancel.set()
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    # -- runner ------------------------------------------------------------
    def run(self) -> None:
        self.status = "running"
        self.started = store.now_ms()
        log_path = self.cwd / "binwalk.json"
        self.emit({"type": "status", "status": "running"})
        self.emit({"type": "cmd", "cmd": self.cmd})
        if self.preview:
            self.emit({"type": "preview", "preview": self.preview})
        if self.entropy:
            self.emit({"type": "entropy", "blocks": self.entropy})

        env = dict(os.environ)
        env.setdefault("RUST_LOG", "info")
        env["NO_COLOR"] = "1"
        env.setdefault("CLICOLOR", "0")

        try:
            self._proc = subprocess.Popen(
                self.cmd,
                cwd=str(self.cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=env,
            )
        except FileNotFoundError:
            self.status = "failed"
            self.error = "binwalk не найден"
            self.emit({"type": "error", "message": self.error})
            self.emit({"type": "done", "status": "failed"})
            self.finished = store.now_ms()
            return
        except Exception as exc:  # pragma: no cover
            self.status = "failed"
            self.error = str(exc)
            self.emit({"type": "error", "message": self.error})
            self.emit({"type": "done", "status": "failed"})
            self.finished = store.now_ms()
            return

        def pump(stream, kind: str) -> None:
            try:
                for line in iter(stream.readline, ""):
                    line = line.rstrip("\n")
                    if not line.strip():
                        continue
                    self.emit({"type": kind, "line": line})
            except Exception:
                pass
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        threads = [
            threading.Thread(target=pump, args=(self._proc.stdout, "stdout"), daemon=True),
            threading.Thread(target=pump, args=(self._proc.stderr, "stderr"), daemon=True),
        ]
        for th in threads:
            th.start()

        seen = 0
        def consume_log() -> None:
            nonlocal seen
            while self._proc is not None and self._proc.poll() is None:
                got = 0
                for obj in _iter_json_objects(log_path):
                    got += 1
                    if got <= seen:
                        continue
                    seen = got
                    self.results.append(obj)
                    if isinstance(obj, dict) and "Analysis" in obj:
                        block = obj["Analysis"] or {}
                        self.emit(
                            {
                                "type": "result",
                                "file": block.get("file_path"),
                                "count": len(block.get("file_map") or []),
                            }
                        )
                    elif isinstance(obj, dict) and "Entropy" in obj:
                        self.emit({"type": "entropy_log"})
                time.sleep(0.2)

        watcher = threading.Thread(target=consume_log, daemon=True)
        watcher.start()

        code = self._proc.wait()
        for th in threads:
            th.join(timeout=2)
        # final sweep of the log after the process is gone
        for obj in _iter_json_objects(log_path):
            if obj not in self.results:
                self.results.append(obj)
        watcher.join(timeout=1)

        self.exit_code = code
        self.finished = store.now_ms()
        self.summary = summarize(self.results, self.size)
        self.status = "cancelled" if self._cancel.is_set() else (
            "done" if code == 0 else "failed"
        )
        if self.status == "failed":
            self.error = f"binwalk завершился с кодом {code}"
        self.emit(
            {
                "type": "done",
                "status": self.status,
                "exit_code": code,
                "summary": self.summary,
            }
        )
        self._persist()

    def _persist(self) -> None:
        try:
            report = {
                "job": self.public(),
                "preview": self.preview,
                "entropy": self.entropy,
                "summary": self.summary,
                "results": self.results,
                "log": [e for e in self.events if e.get("type") in ("stdout", "stderr", "error")],
            }
            out = self.cwd / "report.json"
            with out.open("w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
            store.push_history(
                {
                    "id": self.id,
                    "name": self.display_name,
                    "size": self.size,
                    "status": self.status,
                    "created": self.created,
                    "finished": self.finished,
                    "found": (self.summary or {}).get("count", 0),
                    "folder": str(self.cwd),
                }
            )
        except Exception:
            pass


class JobManager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def create(self, file_path: Path, display_name: str, size: int, options: dict,
               cmd: list[str], cwd: Path) -> Job:
        job_id = uuid.uuid4().hex[:12]
        job = Job(job_id, file_path, display_name, size, options, cmd, cwd)
        with self._lock:
            self.jobs[job_id] = job
        return job

    def start(self, job: Job) -> None:
        threading.Thread(target=job.run, daemon=True).start()

    def recent(self, limit: int = 12) -> list[dict]:
        jobs = sorted(self.jobs.values(), key=lambda j: j.created, reverse=True)
        return [j.public() for j in jobs[:limit]]


manager = JobManager()


def build_command(binwalk_path: str, options: dict, target: Path, job_dir: Path) -> list[str]:
    cmd = [binwalk_path, "--log", str(job_dir / "binwalk.json")]
    if options.get("extract"):
        cmd.append("--extract")
    if options.get("carve"):
        cmd.append("--carve")
    if options.get("recursive"):
        cmd.append("--matryoshka")
    if options.get("search_all"):
        cmd.append("--search-all")
    threads = int(options.get("threads") or 0)
    if threads > 0:
        cmd += ["--threads", str(threads)]
    include = [s for s in (options.get("include") or []) if s]
    exclude = [s for s in (options.get("exclude") or []) if s]
    if include:
        cmd += ["--include", ",".join(include)]
    elif exclude:
        cmd += ["--exclude", ",".join(exclude)]
    directory = store.safe_name(options.get("directory") or "extractions")
    cmd += ["--directory", directory, str(target)]
    return cmd


def shell_quote(cmd: list[str]) -> str:
    out = []
    for part in cmd:
        if part and all(c.isalnum() or c in "-_./=:," for c in part):
            out.append(part)
        else:
            out.append("'" + part.replace("'", "'\\''") + "'")
    return " ".join(out)


def unique_job_dir(name: str) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = store.jobs_dir() / f"{stamp}-{store.safe_name(name, 'job')[:40]}-{uuid.uuid4().hex[:6]}"
    (base / "out").mkdir(parents=True, exist_ok=True)
    return base


def list_extracted(job: Job, limit: int = 400) -> list[dict]:
    """Walk only extraction roots; never expose the uploaded input or job logs."""
    rows: list[dict] = []
    roots = [job.cwd / store.safe_name(job.options.get("directory") or "extractions"), job.cwd / "out"]
    for entry in job.results:
        block = entry.get("Analysis") if isinstance(entry, dict) else None
        if not block:
            continue
        for val in (block.get("extractions") or {}).values():
            out = val.get("output_directory")
            if out:
                candidate = Path(out)
                roots.append(candidate if candidate.is_absolute() else job.cwd / candidate)
    seen = set()
    base = job.cwd.resolve()
    for root in roots:
        if not root.exists() or not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if len(rows) >= limit:
                break
            key = str(path.resolve())
            if key in seen:
                continue
            seen.add(key)
            try:
                st = path.stat()
                rel = path.resolve().relative_to(base)
            except (OSError, ValueError):
                # External extraction paths are shown by basename only.
                try:
                    st = path.stat()
                except OSError:
                    continue
                rel = Path(path.name)
            rows.append(
                {
                    "path": str(path),
                    "rel": str(rel),
                    "name": path.name,
                    "dir": path.is_dir(),
                    "size": 0 if path.is_dir() else st.st_size,
                }
            )
    return rows
