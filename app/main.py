"""FastAPI application: concise REST API, SSE live stream, and zero-build static web UI."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import traceback
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import (
    BILIBILI_CATEGORIES,
    COOKIES_DIR,
    DATA_DIR,
    DB_PATH,
    DEFAULT_REWRITE_PROMPT,
    DEFAULT_TID_PROMPT,
    DOWNLOADS_DIR,
    PROVIDER_PRESETS,
    WEB_DIR,
    ensure_dirs,
)
from app.core.ai import AiOptions, async_test_ai_connection, close_ai_clients
from app.core.bili_auth import BiliQrLoginManager, check_and_refresh_bilibili_cookie
from app.core.cookies import get_cookie_status, save_cookie, test_bilibili_cookie, test_youtube_cookie
from app.core.pot import PotServerManager
from app.core.storage import inspect_ramdisk_path
from app.core.thumb_cache import ThumbnailProxyCache, ThumbnailProxyError
from app.core.ytdlp import YtDlpOptions, classify_url, extract_batch_urls, normalized_video_key
from app.db import Database
from app.worker import QueueWorker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("bilisync")

_ALLOWED_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "testserver"})
_MUTATING_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})
_MAX_COOKIE_UPLOAD_BYTES = 2 * 1024 * 1024  # 2 MiB
_MAX_LOG_ENTRIES = 200
_GZIP_SKIP_PATHS = frozenset({"/api/events", "/api/proxy-image"})


class _SelectiveGZipMiddleware:
    """Apply GZip compression to JSON/JS/CSS responses while bypassing SSE streams & images."""

    def __init__(self, app: ASGIApp, minimum_size: int = 1024) -> None:
        self._raw_app = app
        self._gzip_app = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http" and scope.get("path") not in _GZIP_SKIP_PATHS:
            await self._gzip_app(scope, receive, send)
            return
        await self._raw_app(scope, receive, send)


class _ImmutableStaticFiles(StaticFiles):
    """StaticFiles subclass adding immutable long-term caching for content-hashed Vite assets."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


class _RingLogHandler(logging.Handler):
    """Captures recent application logs into a bounded ring buffer and publishes SSE log events."""

    def __init__(self, buffer: deque[dict[str, Any]], worker: QueueWorker) -> None:
        super().__init__(level=logging.INFO)
        self._buffer = buffer
        self._worker = worker
        self._seq = 0

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._seq += 1
            message = record.getMessage()
            if record.exc_info:
                exc_text = "".join(traceback.format_exception(*record.exc_info)).strip()
                if exc_text:
                    message = f"{message}\n{exc_text}"
            if len(message) > 2000:
                message = message[:1997] + "..."
            entry = {
                "id": self._seq,
                "ts": datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
                "level": record.levelname,
                "logger": record.name,
                "message": message,
            }
            self._buffer.append(entry)
            self._worker.publish("log", entry)
        except Exception:
            pass


def _extract_host_name(raw_host: str) -> str:
    cleaned = (raw_host or "").strip()
    if not cleaned:
        return ""
    try:
        parsed = urlparse(cleaned if "://" in cleaned else f"http://{cleaned}")
        return (parsed.hostname or "").lower()
    except ValueError:
        return ""


def _mask_api_key(key: str) -> str:
    raw = (key or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return "*" * len(raw)
    return f"{raw[:4]}...{raw[-4:]}"


def _public_settings(settings: dict[str, Any]) -> dict[str, Any]:
    raw_key = str(settings.get("api_key") or "").strip()
    return {
        **settings,
        "api_key": "",
        "api_key_configured": bool(raw_key),
        "api_key_masked": _mask_api_key(raw_key),
    }


class EnqueueRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)
    limit: int | None = Field(default=None, ge=0)

    @field_validator("url")
    @classmethod
    def _validate_http_url(cls, value: str) -> str:
        cleaned = (value or "").strip()
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise ValueError("仅支持 http:// 或 https:// 链接")
        return cleaned


class ReviewSubmitRequest(BaseModel):
    action: str = Field(..., pattern="^(approve|skip|cancel)$")
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    tid: int | None = None


class RetryRequest(BaseModel):
    re_review: bool = False


class BatchEnqueueRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=200)
    limit: int | None = Field(default=None, ge=0)


class BatchReviewItem(BaseModel):
    task_id: int
    action: str = Field(default="approve", pattern="^(approve|skip|cancel)$")
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    tid: int | None = None


class BatchReviewRequest(BaseModel):
    items: list[BatchReviewItem] = Field(..., min_length=1, max_length=200)


class BatchRetryRequest(BaseModel):
    task_ids: list[int] = Field(..., min_length=1, max_length=200)
    re_review: bool = False


class AiTestRequest(BaseModel):
    provider: str | None = None
    model_name: str | None = None
    api_key: str | None = None
    api_base_url: str | None = None
    ai_proxy: str | None = None


class RamdiskCheckRequest(BaseModel):
    ramdisk_path: str | None = None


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
    bili_qr_manager = BiliQrLoginManager()
    pot_manager = PotServerManager(state_dir=db_path.parent)
    thumb_cache = ThumbnailProxyCache(db_path.parent / "thumb_cache")
    log_buffer: deque[dict[str, Any]] = deque(maxlen=_MAX_LOG_ENTRIES)
    log_handler = _RingLogHandler(log_buffer, worker)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        app_logger = logging.getLogger("app")
        bili_logger = logging.getLogger("bilisync")
        if app_logger.level == logging.NOTSET or app_logger.level > logging.INFO:
            app_logger.setLevel(logging.INFO)
        if bili_logger.level == logging.NOTSET or bili_logger.level > logging.INFO:
            bili_logger.setLevel(logging.INFO)
        logs_dir = db_path.parent / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            logs_dir / "bilisync.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        app_logger.addHandler(log_handler)
        bili_logger.addHandler(log_handler)
        app_logger.addHandler(file_handler)
        bili_logger.addHandler(file_handler)
        recovered = db.reset_interrupted_tasks()
        if recovered:
            logger.info("启动自愈：已复位 %d 个中断中的任务", recovered)
        reconciled = await asyncio.to_thread(worker.reconcile_missing_cached_media)
        if reconciled["total"]:
            logger.info(
                "启动自愈：已退回 %d 个缓存丢失的待上传任务，并清理 %d 条失效预下载路径",
                reconciled["requeued"],
                reconciled["cleared"],
            )
        pot_start_task: asyncio.Task | None = None
        if start_worker:
            init_settings = db.get_settings()
            if init_settings.get("pot_enabled", True):
                async def _bg_start_pot() -> None:
                    try:
                        await asyncio.to_thread(
                            pot_manager.start,
                            init_settings.get("pot_base_url", ""),
                            proxy=init_settings.get("proxy", ""),
                        )
                    except Exception as exc:
                        logger.debug("后台启动 PO Token 服务失败: %s", exc)

                pot_start_task = asyncio.create_task(_bg_start_pot(), name="bilisync-pot-startup")
            worker.start()
        try:
            yield
        finally:
            if pot_start_task is not None and not pot_start_task.done():
                pot_start_task.cancel()
                try:
                    await pot_start_task
                except (asyncio.CancelledError, Exception):
                    pass
            await worker.stop()
            await close_ai_clients()
            await thumb_cache.close()
            pot_manager.stop()
            app_logger.removeHandler(log_handler)
            bili_logger.removeHandler(log_handler)
            app_logger.removeHandler(file_handler)
            bili_logger.removeHandler(file_handler)
            file_handler.close()
            db.close()

    app = FastAPI(title="BiliSync v2", lifespan=lifespan)
    app.add_middleware(_SelectiveGZipMiddleware, minimum_size=1024)
    app.state.db = db
    app.state.worker = worker
    app.state.bili_qr_manager = bili_qr_manager
    app.state.pot_manager = pot_manager
    app.state.thumb_cache = thumb_cache
    app.state.log_buffer = log_buffer

    @app.middleware("http")
    async def _local_security_guard(request: Request, call_next):
        # Prevent DNS rebinding against localhost API.
        host_header = request.headers.get("host", "")
        if host_header:
            hostname = _extract_host_name(host_header)
            if hostname not in _ALLOWED_LOCAL_HOSTS:
                return JSONResponse(status_code=403, content={"detail": "禁止非本机 Host 访问"})

        # Prevent cross-site simple-request CSRF from external web pages.
        if request.method.upper() in _MUTATING_METHODS:
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
                return JSONResponse(status_code=403, content={"detail": "已拦截跨站请求"})

            origin = (request.headers.get("origin") or "").strip()
            if origin and _extract_host_name(origin) not in _ALLOWED_LOCAL_HOSTS:
                return JSONResponse(status_code=403, content={"detail": "禁止跨站 Origin 请求"})

            if not origin and not sec_fetch_site:
                referer = (request.headers.get("referer") or "").strip()
                if referer and _extract_host_name(referer) not in _ALLOWED_LOCAL_HOSTS:
                    return JSONResponse(status_code=403, content={"detail": "禁止跨站 Referer 请求"})

        return await call_next(request)

    # ---------- metadata / settings ----------

    @app.get("/api/meta")
    def get_meta() -> JSONResponse:
        return JSONResponse(
            content={
                "providers": PROVIDER_PRESETS,
                "categories": BILIBILI_CATEGORIES,
                "default_rewrite_prompt": DEFAULT_REWRITE_PROMPT,
                "default_tid_prompt": DEFAULT_TID_PROMPT,
            },
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return _public_settings(db.get_settings())

    @app.put("/api/settings")
    async def put_settings(payload: dict[str, Any]) -> dict[str, Any]:
        patch = dict(payload)
        if patch.pop("clear_api_key", False):
            patch["api_key"] = ""
        elif "api_key" in patch and not str(patch.get("api_key") or "").strip():
            # Preserve existing API key when the password input is left blank.
            patch.pop("api_key", None)
        updated = db.update_settings(patch)
        if start_worker and ({"pot_enabled", "pot_base_url", "proxy"} & patch.keys()):
            if updated.get("pot_enabled"):
                await asyncio.to_thread(
                    pot_manager.start,
                    updated.get("pot_base_url", ""),
                    proxy=updated.get("proxy", ""),
                )
            else:
                await asyncio.to_thread(pot_manager.stop)
        worker.wake()
        worker.publish("state", worker.snapshot_state())
        return _public_settings(updated)

    @app.post("/api/settings/test-ai")
    async def test_ai_settings(req: AiTestRequest | None = None) -> dict[str, Any]:
        saved = db.get_settings()
        merged = dict(saved)
        if req is not None:
            for field in ("provider", "model_name", "api_base_url", "ai_proxy"):
                val = getattr(req, field)
                if val is not None:
                    merged[field] = val.strip()
            if req.api_key is not None and req.api_key.strip():
                merged["api_key"] = req.api_key.strip()
        return await async_test_ai_connection(AiOptions.from_settings(merged))

    @app.post("/api/settings/check-ramdisk")
    async def check_ramdisk_settings(req: RamdiskCheckRequest | None = None) -> dict[str, Any]:
        saved = db.get_settings()
        target_path = (
            req.ramdisk_path.strip()
            if (req is not None and req.ramdisk_path is not None)
            else str(saved.get("ramdisk_path") or "").strip()
        )
        return await asyncio.to_thread(
            inspect_ramdisk_path,
            target_path,
            default_downloads_dir=downloads_dir,
            create_subdir=True,
        )

    @app.post("/api/storage/cleanup-orphans")
    async def cleanup_orphan_storage(dry_run: bool = False) -> dict[str, Any]:
        return await asyncio.to_thread(worker.cleanup_orphan_media_files, dry_run=dry_run)

    @app.get("/api/logs")
    def get_logs(limit: int = 200) -> dict[str, Any]:
        cap = max(1, min(int(limit), _MAX_LOG_ENTRIES))
        return {"items": list(log_buffer)[-cap:]}

    @app.get("/api/proxy-image")
    async def proxy_image(url: str, size: str = "thumb") -> Response:
        settings = db.get_settings()
        proxy = str(settings.get("proxy") or "").strip()
        try:
            data, ctype = await thumb_cache.get_image(url, proxy=proxy, size=size)
        except ThumbnailProxyError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        return Response(
            content=data,
            media_type=ctype,
            headers={"Cache-Control": "public, max-age=604800, immutable"},
        )

    # ---------- cookies ----------

    @app.get("/api/cookies")
    def list_cookies() -> dict[str, Any]:
        return {
            "bilibili": get_cookie_status("bilibili", cookies_dir),
            "youtube": get_cookie_status("youtube", cookies_dir),
        }

    @app.post("/api/cookies/upload")
    async def upload_cookie(kind: str = Form(...), file: UploadFile = File(...)) -> dict[str, Any]:
        raw = await file.read(_MAX_COOKIE_UPLOAD_BYTES + 1)
        if len(raw) > _MAX_COOKIE_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Cookies 文件过大（上限 2MB）")
        content = raw.decode("utf-8", errors="replace")
        res = save_cookie(kind, file.filename or f"{kind}.txt", content, cookies_dir)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "保存失败"))
        return res

    @app.post("/api/cookies/test/{kind}")
    async def test_cookie(kind: str) -> dict[str, Any]:
        settings = db.get_settings()
        if kind == "bilibili":
            return await asyncio.to_thread(test_bilibili_cookie, cookies_dir, settings["bilibili_proxy"])
        if kind == "youtube":
            return test_youtube_cookie(cookies_dir)
        raise HTTPException(status_code=400, detail="仅支持 bilibili 或 youtube")

    @app.post("/api/cookies/bilibili/qr/start")
    async def start_bilibili_qr() -> dict[str, Any]:
        settings = db.get_settings()
        try:
            return await bili_qr_manager.start_login(proxy=settings["bilibili_proxy"])
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"获取 B 站登录二维码失败: {exc}") from exc

    @app.get("/api/cookies/bilibili/qr/poll/{session_id}")
    async def poll_bilibili_qr(session_id: str) -> dict[str, Any]:
        settings = db.get_settings()
        try:
            return await bili_qr_manager.poll_login(
                session_id,
                cookies_dir=cookies_dir,
                proxy=settings["bilibili_proxy"],
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"轮询 B 站扫码状态失败: {exc}") from exc

    @app.delete("/api/cookies/bilibili/qr/{session_id}")
    def cancel_bilibili_qr(session_id: str) -> dict[str, Any]:
        bili_qr_manager.cancel_login(session_id)
        return {"ok": True}

    @app.post("/api/cookies/bilibili/refresh")
    async def refresh_bilibili_cookie() -> dict[str, Any]:
        settings = db.get_settings()
        return await check_and_refresh_bilibili_cookie(
            cookies_dir=cookies_dir,
            proxy=settings["bilibili_proxy"],
        )

    @app.get("/api/pot/status")
    async def get_pot_status() -> dict[str, Any]:
        settings = db.get_settings()
        st = await asyncio.to_thread(pot_manager.status, settings["pot_base_url"])
        return {
            **st,
            "pot_enabled": settings["pot_enabled"],
            "youtube_cookie_mode": settings["youtube_cookie_mode"],
        }

    @app.post("/api/pot/start")
    async def start_pot_server() -> dict[str, Any]:
        settings = db.get_settings()
        st = await asyncio.to_thread(
            pot_manager.start,
            settings["pot_base_url"],
            proxy=settings["proxy"],
        )
        return {
            **st,
            "pot_enabled": settings["pot_enabled"],
            "youtube_cookie_mode": settings["youtube_cookie_mode"],
        }

    @app.post("/api/pot/stop")
    async def stop_pot_server() -> dict[str, Any]:
        settings = db.get_settings()
        await asyncio.to_thread(pot_manager.stop)
        st = await asyncio.to_thread(pot_manager.status, settings["pot_base_url"])
        return {
            **st,
            "pot_enabled": settings["pot_enabled"],
            "youtube_cookie_mode": settings["youtube_cookie_mode"],
        }

    # ---------- queue & tasks ----------

    @app.get("/api/state")
    async def get_state(compact: bool = False) -> dict[str, Any]:
        return {
            "worker": worker.snapshot_state(),
            "queue": db.list_queue(compact=compact),
        }

    @app.get("/api/history/counts")
    async def get_history_counts() -> dict[str, int]:
        return db.get_history_counts()

    @app.get("/api/history")
    async def get_history(
        status: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> dict[str, Any]:
        if page_size is not None:
            effective_limit = max(1, min(page_size, 200))
        elif limit is not None:
            effective_limit = max(1, min(limit, 500))
        else:
            effective_limit = 50

        if offset is not None:
            effective_offset = max(0, offset)
            effective_page = (effective_offset // effective_limit) + 1
        else:
            effective_page = max(1, page)
            effective_offset = (effective_page - 1) * effective_limit

        items, total = db.list_history_page(
            limit=effective_limit,
            offset=effective_offset,
            status_filter=status,
            query=q,
        )
        total_pages = max(1, (total + effective_limit - 1) // effective_limit)

        if offset is None and total > 0 and effective_page > total_pages:
            effective_page = total_pages
            effective_offset = (effective_page - 1) * effective_limit
            items, total = db.list_history_page(
                limit=effective_limit,
                offset=effective_offset,
                status_filter=status,
                query=q,
            )
            total_pages = max(1, (total + effective_limit - 1) // effective_limit)

        return {
            "items": items,
            "total": total,
            "page": effective_page,
            "page_size": effective_limit,
            "total_pages": total_pages,
            "counts": db.get_history_counts(),
        }

    @app.post("/api/tasks")
    async def enqueue_task(req: EnqueueRequest) -> dict[str, Any]:
        url = req.url.strip()
        settings = db.get_settings()
        limit = req.limit if req.limit is not None else settings["default_batch_limit"]
        kind = classify_url(url)

        if kind in ("playlist", "channel"):
            try:
                pairs = await extract_batch_urls(
                    url,
                    limit=limit,
                    options=YtDlpOptions.from_settings(settings, cookies_dir),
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

    @app.post("/api/tasks/batch")
    async def batch_enqueue_tasks(req: BatchEnqueueRequest) -> dict[str, Any]:
        settings = db.get_settings()
        limit = req.limit if req.limit is not None else settings["default_batch_limit"]
        total_added = 0
        total_skipped = 0
        failed_urls: list[dict[str, str]] = []
        single_pairs: list[tuple[str, str]] = []

        for raw in req.urls:
            cleaned = (raw or "").strip()
            if not cleaned:
                continue
            parsed = urlparse(cleaned)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
                failed_urls.append({"url": cleaned, "error": "仅支持 http:// 或 https:// 链接"})
                continue
            kind = classify_url(cleaned)
            if kind in ("playlist", "channel"):
                try:
                    pairs = await extract_batch_urls(
                        cleaned,
                        limit=limit,
                        options=YtDlpOptions.from_settings(settings, cookies_dir),
                    )
                except RuntimeError as exc:
                    failed_urls.append({"url": cleaned, "error": str(exc)})
                    continue
                res = db.enqueue_items(pairs, source_type=kind, fallback_tid=settings["fallback_tid"])
                total_added += len(res["added"])
                total_skipped += len(res["skipped"])
            else:
                single_pairs.append((normalized_video_key(cleaned), cleaned))

        if single_pairs:
            res = db.enqueue_items(single_pairs, source_type="single", fallback_tid=settings["fallback_tid"])
            total_added += len(res["added"])
            total_skipped += len(res["skipped"])

        if total_added > 0:
            worker.wake()
            worker.publish("refresh", {})

        return {
            "ok": True,
            "added_count": total_added,
            "skipped_count": total_skipped,
            "failed": failed_urls,
        }

    @app.post("/api/tasks/batch-review")
    async def batch_submit_review(req: BatchReviewRequest) -> dict[str, Any]:
        payload = [item.model_dump() for item in req.items]
        return worker.batch_submit_reviews(payload)

    @app.post("/api/tasks/batch-retry")
    async def batch_retry_tasks(req: BatchRetryRequest) -> dict[str, Any]:
        updated = db.batch_retry_tasks(req.task_ids, re_review=req.re_review)
        if updated:
            worker.wake()
            worker.publish("refresh", {})
        return {"ok": True, "retried_count": len(updated), "tasks": updated}

    @app.get("/api/tasks/{task_id}")
    async def get_task_detail(task_id: int) -> dict[str, Any]:
        task = db.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        return task

    @app.post("/api/tasks/{task_id}/review")
    async def submit_review(task_id: int, req: ReviewSubmitRequest) -> dict[str, Any]:
        try:
            task = worker.submit_review(
                task_id,
                action=req.action,
                title=req.title,
                description=req.description,
                tags=req.tags,
                tid=req.tid,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {"ok": True, "task": task}

    @app.post("/api/tasks/{task_id}/review/pause-timer")
    async def pause_review_timer(task_id: int) -> dict[str, Any]:
        ok = worker.pause_review_countdown(task_id)
        return {"ok": ok}

    @app.post("/api/tasks/{task_id}/regenerate-ai")
    async def regenerate_ai(task_id: int) -> dict[str, Any]:
        res = await worker.regenerate_ai_for_task(task_id)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "AI 重新生成失败"))
        return res

    @app.post("/api/tasks/{task_id}/pin")
    async def pin_task(task_id: int) -> dict[str, Any]:
        task = db.pin_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        worker.publish("refresh", {"task_id": task_id})
        return {"ok": True, "task": task}

    @app.post("/api/tasks/{task_id}/predownload")
    async def predownload_task(task_id: int) -> dict[str, Any]:
        try:
            res = worker.request_predownload(task_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if res is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {**res, "worker": worker.snapshot_state()}

    @app.delete("/api/tasks/{task_id}/predownload")
    async def cancel_predownload_task(task_id: int) -> dict[str, Any]:
        removed = worker.cancel_predownload(task_id)
        return {"ok": True, "removed": removed, "worker": worker.snapshot_state()}

    @app.post("/api/tasks/{task_id}/retry")
    async def retry_task(task_id: int, req: RetryRequest | None = None) -> dict[str, Any]:
        re_review = bool(req.re_review) if req else False
        try:
            task = db.retry_task(task_id, re_review=re_review)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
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
        if not worker.is_task_running(task_id) and task["status"] == "pending":
            if db.delete_task_if_status(task_id, "pending"):
                worker.cancel_predownload(task_id)
                worker.cleanup_task_files(task, incomplete_only=False)
                worker.wake()
                worker.publish("refresh", {"task_id": task_id})
                return {"ok": True}
            task = db.get_task(task_id)
            if not task:
                return {"ok": True}
        if worker.is_task_running(task_id) or task["status"] in (
            "awaiting_review",
            "ready_to_download",
            "ready_to_upload",
        ):
            worker.cancel_task(task_id)
        return {"ok": True}

    @app.delete("/api/tasks/{task_id}")
    def delete_task(task_id: int) -> dict[str, Any]:
        if worker.is_task_running(task_id):
            raise HTTPException(status_code=409, detail="任务正在执行，请先取消")
        task = db.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        worker.cancel_predownload(task_id)
        removed_files = worker.cleanup_task_files(task, incomplete_only=False)
        if removed_files:
            logger.info("删除任务 #%d，已清理本地文件: %s", task_id, removed_files)
        db.delete_task(task_id)
        worker.wake()
        worker.publish("refresh", {"task_id": task_id})
        return {"ok": True, "removed_files": removed_files}

    @app.post("/api/queue/pause")
    async def pause_queue() -> dict[str, Any]:
        worker.pause("已手动暂停队列")
        return worker.snapshot_state()

    @app.post("/api/queue/resume")
    async def resume_queue() -> dict[str, Any]:
        worker.resume()
        return worker.snapshot_state()

    @app.post("/api/queue/skip-cooldown")
    async def skip_cooldown() -> dict[str, Any]:
        worker.skip_cooldown()
        return worker.snapshot_state()

    @app.delete("/api/queue/pending")
    def clear_pending() -> dict[str, Any]:
        pending_tasks = [t for t in db.list_queue() if t["status"] == "pending"]
        for t in pending_tasks:
            worker.cancel_predownload(t["id"])
            if t.get("video_path"):
                worker.cleanup_task_files(t, incomplete_only=False)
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
        assets_dir = WEB_DIR / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", _ImmutableStaticFiles(directory=str(assets_dir)), name="assets")
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

        @app.get("/favicon.svg")
        def serve_favicon():
            fav = WEB_DIR / "favicon.svg"
            if fav.is_file():
                return FileResponse(str(fav), media_type="image/svg+xml")
            raise HTTPException(status_code=404, detail="Not found")

        @app.get("/")
        def serve_index():
            return FileResponse(
                str(WEB_DIR / "index.html"),
                headers={"Cache-Control": "no-cache"},
            )

    return app


app = create_app()
