"""FastAPI backend for BinwalkUI."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Form
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, engine, installer, preview, store, video

BASE_DIR = Path(__file__).resolve().parent
STATIC = BASE_DIR / "static"

app = FastAPI(title="BinwalkUI", version=__version__, docs_url="/api/docs", redoc_url=None)

# ------------------------------------------------------------------- static ---


class NoCacheStatic(StaticFiles):
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-store"
        return resp


app.mount("/static", NoCacheStatic(directory=str(STATIC)), name="static")


@app.get("/", response_class=HTMLResponse)
async def index():
    return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"))


@app.get("/favicon.svg")
async def favicon():
    return FileResponse(STATIC / "img" / "mark.svg", media_type="image/svg+xml")


@app.get("/manifest.webmanifest")
async def manifest():
    return JSONResponse(
        {
            "name": "BinwalkUI",
            "short_name": "BinwalkUI",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#07060c",
            "theme_color": "#07060c",
            "icons": [{"src": "/favicon.svg", "sizes": "any", "type": "image/svg+xml"}],
        }
    )


# ---------------------------------------------------------------------- api ---


@app.get("/api/health")
async def health():
    bw = engine.find_binwalk()
    return {
        "ok": True,
        "version": __version__,
        "binwalk": bw,
        "platform": store.platform_info(),
        "ready": bw.get("ok", False),
    }


@app.get("/api/env")
async def env():
    return installer.environment()


@app.get("/api/setup/plan")
async def setup_plan(kind: str = "all"):
    return await asyncio.to_thread(installer.plan, kind)


@app.post("/api/setup/run")
async def setup_run(payload: dict):
    step_id = (payload or {}).get("step") or ""
    ok = installer.start(step_id)
    return {"started": ok, "step": step_id}


@app.get("/api/setup/stream")
async def setup_stream(request: Request, cursor: int = 0):
    async def gen():
        pos = cursor
        idle = 0
        while not await request.is_disconnected():
            snap = installer.snapshot(pos)
            pos = snap["cursor"]
            if snap["events"] or pos == cursor:
                yield "data: " + json.dumps(snap, ensure_ascii=False) + "\n\n"
            if not snap["running"] and snap["status"] in ("done", "failed"):
                idle += 1
                if idle > 1:
                    break
            await asyncio.sleep(0.35)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/api/settings")
async def get_settings():
    return store.load_settings()


@app.post("/api/settings")
async def post_settings(payload: dict):
    return store.save_settings(payload or {})


@app.get("/api/history")
async def history():
    return store.load_history()


@app.get("/api/history/{job_id}/report")
async def history_report(job_id: str):
    entry = next((item for item in store.load_history() if item.get("id") == job_id), None)
    if not entry or not entry.get("folder"):
        raise HTTPException(404, "Запись истории не найдена")
    jobs_root = store.jobs_dir().resolve()
    report_path = (Path(entry["folder"]).resolve() / "report.json")
    try:
        report_path.relative_to(jobs_root)
    except ValueError:
        raise HTTPException(403, "Путь отчёта вне каталога BinwalkUI")
    if not report_path.is_file():
        raise HTTPException(404, "Файл отчёта не найден")
    return FileResponse(report_path, filename=f"{store.safe_name(entry.get('name', 'report'))}-report.json")


# --- analyze -----------------------------------------------------------------


def _resolve_upload(file: UploadFile, job_dir: Path) -> tuple[Path, str, int]:
    name = store.safe_name(file.filename or "firmware.bin")
    dest = job_dir / "in" / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as fh:
        shutil.copyfileobj(file.file, fh, length=1024 * 1024)
    return dest, name, dest.stat().st_size


@app.post("/api/analyze")
async def analyze(
    file: UploadFile | None = File(default=None),
    local_path: str | None = Form(default=None),
    extract: bool = Form(default=False),
    carve: bool = Form(default=False),
    recursive: bool = Form(default=False),
    search_all: bool = Form(default=False),
    threads: int = Form(default=0),
    include: str = Form(default=""),
    exclude: str = Form(default=""),
    directory: str = Form(default="extractions"),
    preview_only: bool = Form(default=False),
):
    bw = engine.find_binwalk()
    options = {
        "extract": bool(extract),
        "carve": bool(carve),
        "recursive": bool(recursive),
        "search_all": bool(search_all),
        "threads": int(threads or 0),
        "include": [s.strip() for s in include.split(",") if s.strip()],
        "exclude": [s.strip() for s in exclude.split(",") if s.strip()],
        "directory": directory or "extractions",
    }

    if preview_only:
        job_dir = engine.unique_job_dir("preview")
        if file is not None:
            target, name, size = await asyncio.to_thread(_resolve_upload, file, job_dir)
        elif local_path and Path(local_path).exists():
            src = Path(local_path).expanduser()
            name = store.safe_name(src.name)
            target = job_dir / "in" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(shutil.copyfile, src, target)
            size = target.stat().st_size
        else:
            raise HTTPException(400, "Файл не получен")
        scan = await asyncio.to_thread(preview.flash_scan, target)
        return {
            "mode": "preview",
            "job": {"id": job_dir.name, "name": name, "size": size, "status": "preview"},
            "preview": scan,
        }

    if not bw.get("ok"):
        raise HTTPException(
            412,
            "Binwalk не найден. Откройте «Окружение» и установите движок — "
            "это займёт пару минут, всё делается по кнопке.",
        )

    job_dir = engine.unique_job_dir(file.filename if file is not None else (local_path or "firmware"))
    if file is not None:
        target, name, size = await asyncio.to_thread(_resolve_upload, file, job_dir)
    elif local_path:
        src = Path(local_path).expanduser()
        if not src.exists():
            raise HTTPException(400, "Путь к файлу не существует")
        target = src.resolve()
        name = src.name
        size = target.stat().st_size
    else:
        raise HTTPException(400, "Нужен файл")

    scan = None
    try:
        scan = await asyncio.to_thread(preview.flash_scan, target)
    except Exception:
        scan = None

    cmd = engine.build_command(bw["path"], options, target, job_dir)
    job = engine.manager.create(target, name, size, options, cmd, job_dir)
    job.preview = scan
    job.entropy = (scan or {}).get("entropy") or []
    engine.manager.start(job)
    return {"mode": "run", "job": job.public(), "preview": scan}


@app.post("/api/video/analyze")
async def analyze_video_file(
    file: UploadFile | None = File(default=None),
    local_path: str | None = Form(default=None),
):
    """Read-only, no-codec video triage that works without the Rust engine."""
    job_dir = engine.unique_job_dir(file.filename if file is not None else (local_path or "video"))
    if file is not None:
        target, name, size = await asyncio.to_thread(_resolve_upload, file, job_dir)
    elif local_path:
        src = Path(local_path).expanduser()
        if not src.is_file():
            raise HTTPException(400, "Путь к видео не существует или указывает не на файл")
        target, name, size = src.resolve(), src.name, src.stat().st_size
    else:
        raise HTTPException(400, "Выберите видеофайл")

    try:
        report = await asyncio.to_thread(video.analyze_video, target)
    except Exception as exc:
        raise HTTPException(400, f"Не удалось прочитать файл: {exc}")

    report["file"]["name"] = name
    report["file"]["size_bytes"] = size
    job_id = job_dir.name
    report_path = job_dir / "report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    created = store.now_ms()
    store.push_history(
        {
            "id": job_id,
            "name": name,
            "size": size,
            "status": report["summary"]["verdict"],
            "created": created,
            "finished": created,
            "found": report["summary"]["indicator_count"],
            "folder": str(job_dir),
        }
    )
    return {
        "mode": "video-report",
        "job": {"id": job_id, "name": name, "size": size, "status": "done", "created": created},
        "report": report,
    }


@app.get("/api/jobs")
async def jobs():
    return {"jobs": engine.manager.recent(), "binwalk": engine.find_binwalk()}


@app.get("/api/jobs/{job_id}")
async def job_info(job_id: str, cursor: int = 0):
    job = engine.manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    events, new_cursor = job.events_since(cursor)
    return {
        "job": job.public(),
        "events": events,
        "cursor": new_cursor,
        "summary": job.summary,
        "preview": job.preview,
        "entropy": job.entropy,
    }


@app.post("/api/jobs/{job_id}/cancel")
async def job_cancel(job_id: str):
    job = engine.manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    job.cancel()
    return {"ok": True}


@app.get("/api/jobs/{job_id}/files")
async def job_files(job_id: str):
    job = engine.manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    return {"files": engine.list_extracted(job), "root": str(job.cwd)}


@app.get("/api/jobs/{job_id}/archive")
async def job_archive(job_id: str):
    job = engine.manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    files = [row for row in engine.list_extracted(job) if not row["dir"]]
    if not files:
        raise HTTPException(404, "В этой задаче пока нет извлечённых файлов")
    from zipfile import ZIP_DEFLATED, ZipFile
    archive = job.cwd / "binwalkui-results.zip"
    base = job.cwd.resolve()
    with ZipFile(archive, "w", compression=ZIP_DEFLATED, compresslevel=6) as zf:
        for row in files:
            path = Path(row["path"])
            try:
                arcname = path.resolve().relative_to(base)
            except ValueError:
                arcname = Path("external") / path.name
            zf.write(path, str(arcname))
    return FileResponse(archive, filename=f"{store.safe_name(job.display_name, 'results')}-results.zip")


@app.get("/api/jobs/{job_id}/report")
async def job_report(job_id: str):
    job = engine.manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    return JSONResponse(
        {
            "job": job.public(),
            "preview": job.preview,
            "summary": job.summary,
            "results": job.results,
        }
    )


@app.get("/api/jobs/{job_id}/trace")
async def job_trace(job_id: str):
    """Every event of the job, as the JSONL log the UI renders."""
    job = engine.manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    return {"events": job.events, "cmd": job.cmd}


# --- demo data ---------------------------------------------------------------


@app.get("/api/demo/{name}")
async def demo(name: str):
    """Serve bundled sample firmware from the repository for the demo gallery."""
    safe = store.safe_name(name)
    root = engine.REPO_ROOT / "tests" / "inputs"
    for cand in (root / safe, root / f"{safe}.bin"):
        if cand.exists():
            return FileResponse(cand, media_type="application/octet-stream", filename=cand.name)
    raise HTTPException(404, "Демо-файл не найден")


@app.get("/api/demo")
async def demo_list():
    root = engine.REPO_ROOT / "tests" / "inputs"
    items = []
    labels = {
        "squashfs": ("squashfs.bin", "SquashFS образ прошивки", "файловая система"),
        "arcadyan": ("arcadyan.bin", "Arcadyan router firmware", "прошивка роутера"),
        "zip": ("zip.bin", "Zip-архив с вложениями", "архив"),
        "jpeg": ("jpeg.bin", "JPEG с EXIF-вставками", "медиа"),
        "yaffs2": ("yaffs2.bin", "YAFFS2 NAND дамп", "NAND"),
        "csman": ("csman_decompression_bomb.bin", "Архив (декомпрессионная бомба)", "архив"),
    }
    for key, (fname, title, kind) in labels.items():
        p = root / fname
        if p.exists():
            items.append(
                {
                    "key": key,
                    "file": fname,
                    "title": title,
                    "kind": kind,
                    "size": p.stat().st_size,
                    "size_h": store.human_size(p.stat().st_size),
                }
            )
    return {"items": items}


# --- shutdown ----------------------------------------------------------------


@app.post("/api/quit")
async def quit_app():
    os._exit(0)
