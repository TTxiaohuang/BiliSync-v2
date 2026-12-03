"""Serial single-queue worker with review countdown, cooldown, backoff retry & auth-alert auto-pause."""
from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import COOKIES_DIR, DOWNLOADS_DIR
from app.core.ai import rewrite_and_recommend
from app.core.upload import classify_error, upload_video
from app.core.ytdlp import (
    cleanup_media_files,
    download_video,
    extract_meta,
    find_cover_for_video,
    is_valid_video,
)
from app.db import Database, now_iso

logger = logging.getLogger(__name__)


class QueueWorker:
    """Strictly serial single-task worker backed by SQLite as the sole source of truth."""

    def __init__(
        self,
        db: Database,
        *,
        downloads_dir: Path = DOWNLOADS_DIR,
        cookies_dir: Path = COOKIES_DIR,
    ) -> None:
        self.db = db
        self.downloads_dir = downloads_dir
        self.cookies_dir = cookies_dir

        self._loop_task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()

        self.paused: bool = False
        self.pause_reason: str = ""
        self.cooldown_until: datetime | None = None

        self.current_task_id: int | None = None
        self.live_progress: dict[str, Any] = {}
        self._cancelled_ids: set[int] = set()

        # Review coordination for the single awaiting_review task
        self._review_event = asyncio.Event()
        self._review_action: str | None = None
        self._review_countdown_paused: bool = False
        self._review_remaining: int | None = None

        # SSE subscribers
        self._subscribers: set[asyncio.Queue] = set()

    # ---------- lifecycle & SSE ----------

    def start(self) -> None:
        if self._loop_task is None or self._loop_task.done():
            self._stop_event.clear()
            self._loop_task = asyncio.create_task(self._run_loop(), name="bilisync-worker")

    async def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        self._review_event.set()
        if self.current_task_id is not None:
            self._cancelled_ids.add(self.current_task_id)
        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass

    def wake(self) -> None:
        self._wake_event.set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def publish(self, event: str, data: dict[str, Any] | None = None) -> None:
        payload = {"event": event, "data": data or {}}
        dead: list[asyncio.Queue] = []
        for q in list(self._subscribers):
            try:
                if q.full():
                    q.get_nowait()
                q.put_nowait(payload)
            except Exception:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    def snapshot_state(self) -> dict[str, Any]:
        cd_sec = 0
        if self.cooldown_until:
            cd_sec = max(0, int((self.cooldown_until - datetime.now()).total_seconds()))
        return {
            "paused": self.paused,
            "pause_reason": self.pause_reason,
            "cooldown_remaining": cd_sec,
            "current_task_id": self.current_task_id,
            "progress": self.live_progress,
            "review": {
                "remaining": self._review_remaining,
                "countdown_paused": self._review_countdown_paused,
            },
        }

    # ---------- operator controls ----------

    def pause(self, reason: str = "") -> None:
        self.paused = True
        self.pause_reason = reason
        self.publish("state", self.snapshot_state())

    def resume(self) -> None:
        self.paused = False
        self.pause_reason = ""
        self.wake()
        self.publish("state", self.snapshot_state())

    def skip_cooldown(self) -> None:
        self.cooldown_until = None
        self.wake()
        self.publish("state", self.snapshot_state())

    def cancel_task(self, task_id: int) -> None:
        self._cancelled_ids.add(task_id)
        if self.current_task_id == task_id:
            self._review_action = "cancel"
            self._review_event.set()
        self.publish("refresh", {"task_id": task_id})

    def pause_review_countdown(self, task_id: int) -> bool:
        if self.current_task_id != task_id:
            return False
        self._review_countdown_paused = True
        self.publish("state", self.snapshot_state())
        return True

    def submit_review(
        self,
        task_id: int,
        *,
        action: str,
        title: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        tid: int | None = None,
    ) -> dict[str, Any] | None:
        task = self.db.get_task(task_id)
        if not task:
            return None
        updates: dict[str, Any] = {}
        if title is not None:
            updates["review_title"] = title[:80]
        if description is not None:
            updates["review_description"] = description[:2000]
        if tags is not None:
            updates["review_tags"] = tags
        if tid is not None:
            updates["review_tid"] = int(tid)
        if action == "approve":
            updates["reviewed"] = True
        if updates:
            task = self.db.update_task(task_id, **updates)

        if self.current_task_id == task_id:
            self._review_action = action
            self._review_event.set()
        elif task and task["status"] == "awaiting_review":
            if action == "skip":
                task = self.db.update_task(task_id, status="skipped", finished_at=now_iso())
            elif action == "approve":
                task = self.db.update_task(task_id, status="pending", reviewed=True)
                self.wake()
        self.publish("refresh", {"task_id": task_id})
        return task

    async def regenerate_ai_for_task(self, task_id: int) -> dict[str, Any]:
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "任务不存在"}
        self.pause_review_countdown(task_id)
        settings = self.db.get_settings()
        res = await asyncio.to_thread(
            rewrite_and_recommend,
            title=task["original_title"],
            description=task["original_description"],
            tags=task["original_tags"],
            provider=settings["provider"],
            model_name=settings["model_name"],
            api_key=settings["api_key"],
            api_base_url=settings["api_base_url"],
            fallback_tid=settings["fallback_tid"],
            rewrite_prompt=settings["rewrite_prompt"],
            tid_prompt=settings["tid_prompt"],
        )
        if not res.get("ok"):
            return res
        updated = self.db.update_task(
            task_id,
            review_title=res["title"],
            review_description=res["description"],
            review_tags=res["tags"],
            review_tid=res["tid"],
            tid_reason=res.get("tid_reason", ""),
        )
        self.publish("refresh", {"task_id": task_id})
        return {"ok": True, "task": updated}

    # ---------- main loop ----------

    async def _run_loop(self) -> None:
        logger.info("BiliSync worker 已启动")
        while not self._stop_event.is_set():
            try:
                if self.paused:
                    await self._wait_or_wake(1.5)
                    continue

                if self.cooldown_until:
                    remaining = (self.cooldown_until - datetime.now()).total_seconds()
                    if remaining > 0:
                        self.publish("state", self.snapshot_state())
                        await self._wait_or_wake(min(1.0, remaining))
                        continue
                    self.cooldown_until = None
                    self.publish("state", self.snapshot_state())

                task = self.db.next_runnable_task()
                if not task:
                    await self._wait_or_wake(2.0)
                    continue

                await self.process_one(task)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("worker 主循环异常，2 秒后继续")
                await asyncio.sleep(2.0)

    async def _wait_or_wake(self, seconds: float) -> None:
        self._wake_event.clear()
        try:
            await asyncio.wait_for(self._wake_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def _set_progress(self, task_id: int, stage: str, percent: int, message: str) -> None:
        self.live_progress = {
            "task_id": task_id,
            "stage": stage,
            "percent": percent,
            "message": message,
        }
        self.publish("state", self.snapshot_state())

    def _is_cancelled(self, task_id: int) -> bool:
        return task_id in self._cancelled_ids

    async def process_one(self, task: dict[str, Any]) -> None:
        task_id = task["id"]
        self.current_task_id = task_id
        self._cancelled_ids.discard(task_id)
        settings = self.db.get_settings()

        try:
            # 1. Extract metadata (skip if already extracted)
            if not task["original_title"] and not task["reviewed"]:
                self.db.update_task(task_id, status="extracting", error="", error_kind="")
                self._set_progress(task_id, "extracting", 10, "正在提取 YouTube 元数据...")
                self.publish("refresh", {"task_id": task_id})

                meta = await extract_meta(task["url"], proxy=settings["proxy"], cookies_dir=self.cookies_dir)
                if self._is_cancelled(task_id):
                    self._mark_cancelled(task_id)
                    return
                if not meta.get("ok"):
                    self._handle_failure(task_id, meta.get("error") or "元数据提取失败", settings)
                    return
                task = self.db.update_task(
                    task_id,
                    url=meta["url"],
                    original_title=meta["title"],
                    original_description=meta["description"],
                    original_tags=meta["tags"],
                    thumbnail_url=meta.get("thumbnail", ""),
                )

            # 2. AI rewrite + TID recommendation (skip if already rewritten)
            if not task["review_title"] and not task["reviewed"]:
                self.db.update_task(task_id, status="rewriting")
                self._set_progress(task_id, "rewriting", 25, "AI 正在改写标题、简介、标签与分区...")
                self.publish("refresh", {"task_id": task_id})

                ai_res = await asyncio.to_thread(
                    rewrite_and_recommend,
                    title=task["original_title"],
                    description=task["original_description"],
                    tags=task["original_tags"],
                    provider=settings["provider"],
                    model_name=settings["model_name"],
                    api_key=settings["api_key"],
                    api_base_url=settings["api_base_url"],
                    fallback_tid=settings["fallback_tid"],
                    rewrite_prompt=settings["rewrite_prompt"],
                    tid_prompt=settings["tid_prompt"],
                )
                if self._is_cancelled(task_id):
                    self._mark_cancelled(task_id)
                    return
                if not ai_res.get("ok"):
                    self._handle_failure(task_id, ai_res.get("error") or "AI 改写失败", settings)
                    return
                task = self.db.update_task(
                    task_id,
                    review_title=ai_res["title"],
                    review_description=ai_res["description"],
                    review_tags=ai_res["tags"],
                    review_tid=ai_res["tid"],
                    tid_reason=ai_res.get("tid_reason", ""),
                )

            # 3. Review gate (if enabled and not yet reviewed)
            if settings["require_review"] and not task["reviewed"]:
                self.db.update_task(task_id, status="awaiting_review")
                self._set_progress(task_id, "awaiting_review", 35, "等待人工审核...")
                self.publish("refresh", {"task_id": task_id})

                action = await self._wait_for_review(task_id, settings["review_timeout_seconds"])
                if action == "cancel" or self._is_cancelled(task_id):
                    self._mark_cancelled(task_id)
                    return
                if action == "skip":
                    self.db.update_task(task_id, status="skipped", finished_at=now_iso())
                    self.publish("refresh", {"task_id": task_id})
                    return
                task = self.db.update_task(task_id, reviewed=True)

            # 4. Download video (smart-skip if valid local file + cover already exist)
            task = self.db.get_task(task_id) or task
            existing_vpath = Path(task["video_path"]) if task["video_path"] else None
            need_download = not (
                existing_vpath
                and is_valid_video(existing_vpath)
                and find_cover_for_video(existing_vpath)
            )
            if need_download:
                self.db.update_task(task_id, status="downloading")
                self._set_progress(task_id, "downloading", 40, "开始下载视频...")
                self.publish("refresh", {"task_id": task_id})

                dl = await download_video(
                    task["url"],
                    downloads_dir=self.downloads_dir,
                    cookies_dir=self.cookies_dir,
                    proxy=settings["proxy"],
                    timeout=settings["download_timeout_seconds"],
                    cancel_check=lambda: self._is_cancelled(task_id),
                    on_progress=lambda pct, msg: self._set_progress(task_id, "downloading", pct, msg),
                )
                if dl.get("cancelled") or self._is_cancelled(task_id):
                    self._mark_cancelled(task_id)
                    return
                if not dl.get("ok"):
                    self._handle_failure(task_id, dl.get("error") or "视频下载失败", settings)
                    return
                task = self.db.update_task(task_id, video_path=dl["video_path"])
            else:
                self._set_progress(task_id, "downloading", 100, "检测到本地完整视频，跳过下载")

            # 5. Upload to Bilibili
            self.db.update_task(task_id, status="uploading")
            self._set_progress(task_id, "uploading", 0, "准备上传到 B 站...")
            self.publish("refresh", {"task_id": task_id})

            up = await upload_video(
                video_path=task["video_path"],
                title=task["review_title"] or task["original_title"],
                description=task["review_description"] or task["original_description"],
                tags=task["review_tags"] or task["original_tags"],
                tid=task["review_tid"] or settings["fallback_tid"],
                source_url=task["url"],
                cookies_dir=self.cookies_dir,
                proxy=settings["proxy"],
                on_progress=lambda pct, msg: self._set_progress(task_id, "uploading", pct, msg),
            )
            if self._is_cancelled(task_id):
                self._mark_cancelled(task_id)
                return
            if not up.get("ok"):
                self._handle_failure(
                    task_id,
                    up.get("error") or "B 站上传失败",
                    settings,
                    explicit_kind=up.get("error_kind"),
                )
                return

            # Success!
            self.db.update_task(
                task_id,
                status="done",
                bvid=up.get("bvid", ""),
                aid=up.get("aid", ""),
                error="",
                error_kind="",
                finished_at=now_iso(),
            )
            if settings["auto_cleanup_files"] and task["video_path"]:
                removed = cleanup_media_files(task["video_path"], self.downloads_dir)
                logger.info("上传完成，已清理本地文件: %s", removed)

            self._start_cooldown(settings)
            self.publish("refresh", {"task_id": task_id})
        finally:
            self.current_task_id = None
            self.live_progress = {}
            self._review_remaining = None
            self._review_countdown_paused = False
            self._cancelled_ids.discard(task_id)
            self.publish("state", self.snapshot_state())

    async def _wait_for_review(self, task_id: int, timeout_seconds: int) -> str:
        self._review_event.clear()
        self._review_action = None
        self._review_countdown_paused = False
        self._review_remaining = timeout_seconds if timeout_seconds > 0 else None
        self.publish("state", self.snapshot_state())

        while not self._stop_event.is_set():
            if self._is_cancelled(task_id):
                return "cancel"
            if self._review_event.is_set():
                return self._review_action or "approve"

            try:
                await asyncio.wait_for(self._review_event.wait(), timeout=1.0)
                return self._review_action or "approve"
            except asyncio.TimeoutError:
                if self._review_remaining is not None and not self._review_countdown_paused:
                    self._review_remaining -= 1
                    self.publish("state", self.snapshot_state())
                    if self._review_remaining <= 0:
                        return "approve"
        return "cancel"

    def _start_cooldown(self, settings: dict[str, Any]) -> None:
        base_sec = max(60, int(settings["upload_interval_minutes"]) * 60)
        jitter = float(settings["jitter_ratio"])
        factor = random.uniform(max(0.1, 1.0 - jitter), 1.0 + jitter)
        delay = max(30, int(base_sec * factor))
        self.cooldown_until = datetime.now() + timedelta(seconds=delay)
        logger.info("进入上传冷却期: %d 秒", delay)

    def _mark_cancelled(self, task_id: int) -> None:
        self.db.update_task(
            task_id,
            status="failed",
            error="任务已手动取消",
            error_kind="cancelled",
            finished_at=now_iso(),
        )
        self.publish("refresh", {"task_id": task_id})

    def _handle_failure(
        self,
        task_id: int,
        error: str,
        settings: dict[str, Any],
        *,
        explicit_kind: str | None = None,
    ) -> None:
        kind = explicit_kind or classify_error(error)
        task = self.db.get_task(task_id)
        retry_count = int(task["retry_count"]) if task else 0

        if kind == "fatal_auth":
            self.db.update_task(
                task_id,
                status="failed",
                error=error,
                error_kind="fatal_auth",
                finished_at=now_iso(),
            )
            self.pause(f"检测到 B 站登录失效或风控，队列已自动暂停：{error[:160]}")
            self.publish("refresh", {"task_id": task_id})
            return

        if kind == "transient" and retry_count < int(settings["max_retries"]):
            base_delay = int(settings["base_retry_delay"])
            delay = min(600, base_delay * (2 ** retry_count))
            next_at = (datetime.now() + timedelta(seconds=delay)).isoformat(timespec="seconds")
            self.db.update_task(
                task_id,
                status="pending",
                retry_count=retry_count + 1,
                next_retry_at=next_at,
                error=f"临时错误，将在 {delay} 秒后第 {retry_count + 1} 次重试：{error[:240]}",
                error_kind="transient",
            )
            self.publish("refresh", {"task_id": task_id})
            return

        self.db.update_task(
            task_id,
            status="failed",
            error=error,
            error_kind=kind,
            finished_at=now_iso(),
        )
        self.publish("refresh", {"task_id": task_id})
