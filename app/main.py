"""FastAPI application: concise REST API, SSE live stream, and zero-build static web UI."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import (
    BILIBILI_CATEGORIES,
    COOKIES_DIR,
    DATA_DIR,
    DB_PATH,
    DEFAULT_REWRITE_PROMPT,
    DOWNLOADS_DIR,
    PROVIDER_PRESETS,
    WEB_DIR,
    ensure_dirs,
)
from app.core.cookies import get_cookie_status, save_cookie, test_bilibili_cookie, test_youtube_cookie
from app.core.ytdlp import classify_url, extract_batch_urls, normalized_video_key
from app.db import Database
from app.worker import QueueWorker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("bilisync")


class EnqueueRequest(BaseModel):
    url: str = Field(..., min_length=4)
    limit: int | None = Field(default=None, ge=0)


class ReviewSubmitRequest(BaseModel):
    action: str = Field(..., pattern="^(approve|skip|cancel)$")
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    tid: int | None = None


def create_app(
    *,
    db_path: Path = DB_PATH,
    downloads_dir: Path = DOWNLOADS_DIR,
    cookies_dir: Path = COOKIES_DIR,
    start_worker: bool = True,
) -> FastAPI:
    ensure_dirs(db_path.parent)
    db = Database(db_path)
    db.init()
    worker = QueueWorker(db, downloads_dir=downloads_dir, cookies_dir=cookies_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        recovered = db.reset_interrupted_tasks()
        if recovered:
            logger.info("启动自愈：已复位 %d 个中断中的任务", recovered)
        if start_worker:
            worker.start()
        try:
            yield
        finally:
            await worker.stop()

    app = FastAPI(title="BiliSync v2", lifespan=lifespan)
    app.state.db = db
    app.state.worker = worker

    # ---------- metadata / settings ----------

    @app.get("/api/meta")
    def get_meta() -> dict[str, Any]:
        return {
            "providers": PROVIDER_PRESETS,
            "categories": BILIBILI_CATEGORIES,
            "default_rewrite_prompt": DEFAULT_REWRITE_PROMPT,
        }

    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return db.get_settings()

    @app.put("/api/settings")
    def put_settings(payload: dict[str, Any]) -> dict[str, Any]:
        updated = db.update_settings(payload)
        worker.publish("state", worker.snapshot_state())
        return updated

    # ---------- cookies ----------

    @app.get("/api/cookies")
    def list_cookies() -> dict[str, Any]:
        return {
            "bilibili": get_cookie_status("bilibili", cookies_dir),
            "youtube": get_cookie_status("youtube", cookies_dir),
        }

    @app.post("/api/cookies/upload")
    async def upload_cookie(kind: str = Form(...), file: UploadFile = File(...)) -> dict[str, Any]:
        raw = await file.read()
        content = raw.decode("utf-8", errors="replace")
        res = save_cookie(kind, file.filename or f"{kind}.txt", content, cookies_dir)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "保存失败"))
        return res

    @app.post("/api/cookies/test/{kind}")
    async def test_cookie(kind: str) -> dict[str, Any]:
        settings = db.get_settings()
        if kind == "bilibili":
            return await asyncio.to_thread(test_bilibili_cookie, cookies_dir, settings["proxy"])
        if kind == "youtube":
            return test_youtube_cookie(cookies_dir)
        raise HTTPException(status_code=400, detail="仅支持 bilibili 或 youtube")

    # ---------- queue & tasks ----------

    @app.get("/api/state")
    def get_state() -> dict[str, Any]:
        return {
            "worker": worker.snapshot_state(),
            "queue": db.list_queue(),
        }

    @app.get("/api/history")
    def get_history(status: str | None = None, limit: int = 200) -> dict[str, Any]:
        return {"items": db.list_history(limit=min(limit, 500), status_filter=status)}

    @app.post("/api/tasks")
    async def enqueue_task(req: EnqueueRequest) -> dict[str, Any]:
        url = req.url.strip()
        settings = db.get_settings()
        limit = req.limit if req.limit is not None else settings["default_batch_limit"]
        kind = classify_url(url)

        if kind in ("playlist", "channel"):
            try:
                pairs = await extract_batch_urls(
                    url, limit=limit, proxy=settings["proxy"], cookies_dir=cookies_dir
                )
            except RuntimeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            res = db.enqueue_items(pairs, source_type=kind, fallback_tid=settings["fallback_tid"])
        else:
            vid_key = normalized_video_key(url)
            res = db.enqueue_items([(vid_key, url)], source_type="single", fallback_tid=settings["fallback_tid"])

        if res["added"]:
            worker.wake()
            worker.publish("refresh", {})
        return {
            "source_type": kind,
            "added_count": len(res["added"]),
            "skipped_count": len(res["skipped"]),
            "added": res["added"],
            "skipped": res["skipped"],
        }

    @app.post("/api/tasks/{task_id}/review")
    def submit_review(task_id: int, req: ReviewSubmitRequest) -> dict[str, Any]:
        task = worker.submit_review(
            task_id,
            action=req.action,
            title=req.title,
            description=req.description,
            tags=req.tags,
            tid=req.tid,
        )
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {"ok": True, "task": task}

    @app.post("/api/tasks/{task_id}/review/pause-timer")
    def pause_review_timer(task_id: int) -> dict[str, Any]:
        ok = worker.pause_review_countdown(task_id)
        return {"ok": ok}

    @app.post("/api/tasks/{task_id}/regenerate-ai")
    async def regenerate_ai(task_id: int) -> dict[str, Any]:
        res = await worker.regenerate_ai_for_task(task_id)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "AI 重新生成失败"))
        return res

    @app.post("/api/tasks/{task_id}/pin")
    def pin_task(task_id: int) -> dict[str, Any]:
        task = db.pin_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        worker.publish("refresh", {"task_id": task_id})
        return {"ok": True, "task": task}

    @app.post("/api/tasks/{task_id}/retry")
    def retry_task(task_id: int) -> dict[str, Any]:
        task = db.retry_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        worker.wake()
        worker.publish("refresh", {"task_id": task_id})
        return {"ok": True, "task": task}

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel_task(task_id: int) -> dict[str, Any]:
        task = db.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        if worker.current_task_id == task_id:
            worker.cancel_task(task_id)
        elif task["status"] == "pending":
            db.delete_task(task_id)
            worker.publish("refresh", {"task_id": task_id})
        return {"ok": True}

    @app.delete("/api/tasks/{task_id}")
    def delete_task(task_id: int) -> dict[str, Any]:
        if worker.current_task_id == task_id:
            raise HTTPException(status_code=409, detail="任务正在执行，请先取消")
        if not db.delete_task(task_id):
            raise HTTPException(status_code=404, detail="任务不存在")
        worker.publish("refresh", {"task_id": task_id})
        return {"ok": True}

    @app.post("/api/queue/pause")
    def pause_queue() -> dict[str, Any]:
        worker.pause("已手动暂停队列")
        return worker.snapshot_state()

    @app.post("/api/queue/resume")
    def resume_queue() -> dict[str, Any]:
        worker.resume()
        return worker.snapshot_state()

    @app.post("/api/queue/skip-cooldown")
    def skip_cooldown() -> dict[str, Any]:
        worker.skip_cooldown()
        return worker.snapshot_state()

    @app.delete("/api/queue/pending")
    def clear_pending() -> dict[str, Any]:
        removed = db.clear_pending()
        worker.publish("refresh", {})
        return {"removed": removed}

    # ---------- SSE live stream ----------

    @app.get("/api/events")
    async def sse_events():
        q = worker.subscribe()

        async def _stream():
            try:
                init_payload = json.dumps(worker.snapshot_state(), ensure_ascii=False)
                yield f"event: state\ndata: {init_payload}\n\n"
                while True:
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=20.0)
                        ev = msg["event"]
                        data = json.dumps(msg["data"], ensure_ascii=False)
                        yield f"event: {ev}\ndata: {data}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                worker.unsubscribe(q)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ---------- static web UI ----------

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

        @app.get("/")
        def serve_index():
            return FileResponse(str(WEB_DIR / "index.html"))

    return app


app = create_app()
