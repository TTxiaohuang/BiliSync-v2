"""Bounded 4-stage pipeline worker: preprocess -> review -> pre-download (cap=1) -> serial upload + cooldown."""
from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import (
    ACTIVE_STATUSES,
    COOKIES_DIR,
    DEFAULT_FALLBACK_TID,
    DOWNLOADS_DIR,
    PREDOWNLOAD_BUFFER,
    PREPROCESS_AUTO_BUFFER,
    PREPROCESS_REVIEW_BUFFER,
    validate_tid,
)
from app.core.ai import AiOptions, async_rewrite_and_recommend, filter_valid_tags
from app.core.bili_auth import check_and_refresh_bilibili_cookie, is_bilibili_upload_active
from app.core.storage import (
    check_local_disk_space,
    choose_download_target,
    cleanup_orphan_media_in_dirs,
    inspect_ramdisk_path,
    is_disk_full_error,
    move_media_to_local_disk,
    normalize_ramdisk_path,
)
from app.core.upload import classify_error, upload_video
from app.core.utils import EventBus
from app.core.ytdlp import (
    YtDlpOptions,
    cleanup_media_by_id,
    cleanup_media_files,
    download_video,
    estimate_download_size,
    extract_meta,
    extract_video_id,
    find_cover_for_video,
    find_existing_video,
    is_valid_video,
)
from app.db import Database, now_iso

logger = logging.getLogger(__name__)


class ReviewCoordinator:
    """Single source of truth for head awaiting_review task countdown and pause state."""

    def __init__(self) -> None:
        self.task_id: int | None = None
        self.remaining: int | None = None
        self.paused_ids: set[int] = set()
        self.waiting_downstream: bool = False

    def reset(self) -> bool:
        changed = (
            self.task_id is not None
            or self.remaining is not None
            or self.waiting_downstream
        )
        self.task_id = None
        self.remaining = None
        self.waiting_downstream = False
        return changed

    def clear_task(self, task_id: int) -> None:
        self.paused_ids.discard(task_id)
        if self.task_id == task_id:
            self.reset()

    def pause(self, task_id: int) -> None:
        self.paused_ids.add(task_id)

    def is_paused(self, task_id: int) -> bool:
        return task_id in self.paused_ids

    def attach(self, task_id: int, timeout_sec: int) -> bool:
        """Bind or adjust countdown for the current head awaiting_review task. Returns True if state changed."""
        changed = False
        if self.task_id != task_id:
            self.task_id = task_id
            self.remaining = timeout_sec if timeout_sec > 0 else None
            self.waiting_downstream = False
            changed = True
        elif timeout_sec <= 0:
            if self.remaining is not None:
                self.remaining = None
                changed = True
        elif self.remaining is None or self.remaining > timeout_sec:
            self.remaining = timeout_sec
            changed = True
        return changed

    def set_waiting_downstream(self, waiting: bool) -> bool:
        if self.waiting_downstream == waiting:
            return False
        self.waiting_downstream = waiting
        return True

    def tick(self) -> bool:
        """Decrement remaining seconds by 1. Returns True when countdown reaches 0."""
        self.remaining = max(0, (self.remaining or 0) - 1)
        return self.remaining <= 0

    def snapshot(self, *, queue_paused: bool) -> dict[str, Any]:
        paused = queue_paused or (self.task_id is not None and self.task_id in self.paused_ids)
        return {
            "task_id": self.task_id,
            "remaining": self.remaining,
            "countdown_paused": paused,
            "waiting_downstream": self.waiting_downstream,
        }


class QueueWorker:
    """Bounded 4-stage async pipeline backed by SQLite as the sole source of truth.

    Stages:
      1. Preprocess (1 loop): pending -> extracting -> rewriting -> awaiting_review | ready_to_download
         Bounded by PREPROCESS_REVIEW_BUFFER (when require_review) or PREPROCESS_AUTO_BUFFER.
      2. Review (1 loop): drives optional auto-approve countdown for head awaiting_review task.
         Manual batch approval is always allowed for any awaiting_review task.
      3. Download (1 loop): ready_to_download -> downloading -> ready_to_upload
         Strictly capped at PREDOWNLOAD_BUFFER = 1 pre-downloaded video on disk.
      4. Upload (1 loop): strictly serial ready_to_upload -> uploading -> done + anti-risk cooldown.
    """

    _BILI_REFRESH_INTERVAL = 6 * 3600.0
    _PROGRESS_PUBLISH_INTERVAL = 0.25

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
        self._known_download_dirs: set[Path] = {downloads_dir}

        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_tasks: list[asyncio.Task] = []
        self._stop_event = asyncio.Event()
        self._preprocess_wake = asyncio.Event()
        self._review_wake = asyncio.Event()
        self._download_wake = asyncio.Event()
        self._upload_wake = asyncio.Event()

        self.paused: bool = False
        self.pause_reason: str = ""
        self.cooldown_until: datetime | None = None

        self._stage_tasks: dict[str, int | None] = {
            "preprocess": None,
            "download": None,
            "upload": None,
        }
        self._task_progress: dict[int, dict[str, Any]] = {}
        self._last_progress_pub: dict[int, tuple[float, str, int, str]] = {}
        self._last_cooldown_sec: int | None = None
        self._cancelled_ids: set[int] = set()
        self._cancellable_coros: dict[int, asyncio.Task] = {}
        self._regen_ids: set[int] = set()
        self._manual_predownload_ids: list[int] = []

        self.review = ReviewCoordinator()
        self._bus = EventBus(maxsize=64)
        self._last_bili_refresh_check: float = 0.0
        self._restore_runtime_state()

    @property
    def current_task_id(self) -> int | None:
        """Primary active task ID (upload > download > preprocess)."""
        return (
            self._stage_tasks["upload"]
            or self._stage_tasks["download"]
            or self._stage_tasks["preprocess"]
        )

    @property
    def live_progress(self) -> dict[str, Any]:
        cid = self.current_task_id
        if cid is not None and cid in self._task_progress:
            return self._task_progress[cid]
        return {}

    def is_task_running(self, task_id: int) -> bool:
        return task_id in self._stage_tasks.values()

    def _restore_runtime_state(self) -> None:
        try:
            st = self.db.get_runtime_state()
        except Exception:
            return
        self.paused = bool(st.get("paused", False))
        self.pause_reason = str(st.get("pause_reason") or "")
        raw_cd = str(st.get("cooldown_until") or "").strip()
        if raw_cd:
            try:
                cd_dt = datetime.fromisoformat(raw_cd)
                if cd_dt > datetime.now():
                    self.cooldown_until = cd_dt
                else:
                    self.cooldown_until = None
                    self._persist_runtime_state(cooldown_until="")
            except ValueError:
                self.cooldown_until = None

    def _persist_runtime_state(self, **patch: Any) -> None:
        try:
            self.db.set_runtime_state(patch)
        except Exception as exc:
            logger.debug("持久化运行状态失败: %s", exc)

    # ---------- lifecycle & SSE ----------

    def start(self) -> None:
        if any(not t.done() for t in self._loop_tasks):
            return
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        self._stop_event.clear()
        self._loop_tasks = [
            asyncio.create_task(self._preprocess_loop(), name="bilisync-preprocess"),
            asyncio.create_task(self._review_loop(), name="bilisync-review"),
            asyncio.create_task(self._download_loop(), name="bilisync-download"),
            asyncio.create_task(self._upload_loop(), name="bilisync-upload"),
        ]

    async def stop(self) -> None:
        self._stop_event.set()
        self.wake()
        # Do NOT add active tasks to _cancelled_ids on graceful shutdown:
        # cancelling loop tasks lets CancelledError unwind cleanly while preserving
        # RUNNING_STATUSES in SQLite so reset_interrupted_tasks() recovers them on restart.
        for coro in list(self._cancellable_coros.values()):
            if not coro.done():
                coro.cancel()
        for t in self._loop_tasks:
            if not t.done():
                t.cancel()
        if self._loop_tasks:
            await asyncio.gather(*self._loop_tasks, return_exceptions=True)
        self._loop_tasks = []
        self._loop = None

    def _signal_event(self, ev: asyncio.Event) -> None:
        """Thread-safely set an asyncio.Event so cross-thread API calls wake the loop immediately."""
        target_loop = self._loop
        if target_loop is not None and not target_loop.is_closed():
            try:
                current_loop = asyncio.get_running_loop()
            except RuntimeError:
                current_loop = None
            if current_loop is not target_loop:
                target_loop.call_soon_threadsafe(ev.set)
                return
        ev.set()

    def wake(self) -> None:
        self._signal_event(self._preprocess_wake)
        self._signal_event(self._review_wake)
        self._signal_event(self._download_wake)
        self._signal_event(self._upload_wake)

    def subscribe(self) -> asyncio.Queue:
        return self._bus.subscribe()

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._bus.unsubscribe(q)

    def publish(self, event: str, data: dict[str, Any] | None = None) -> None:
        self._bus.publish(event, data)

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
            "stages": dict(self._stage_tasks),
            "progress_by_task": {str(k): v for k, v in self._task_progress.items()},
            "predownload_queue": list(self._manual_predownload_ids),
            "review": self.review.snapshot(queue_paused=self.paused),
        }

    # ---------- operator controls ----------

    def pause(self, reason: str = "") -> None:
        self.paused = True
        self.pause_reason = reason
        self._persist_runtime_state(paused=True, pause_reason=reason)
        self.publish("state", self.snapshot_state())

    def resume(self) -> None:
        self.paused = False
        self.pause_reason = ""
        self._persist_runtime_state(paused=False, pause_reason="")
        self.wake()
        self.publish("state", self.snapshot_state())

    def skip_cooldown(self) -> None:
        self.cooldown_until = None
        self._last_cooldown_sec = None
        self._persist_runtime_state(cooldown_until="")
        self._signal_event(self._upload_wake)
        self._signal_event(self._download_wake)
        self.publish("state", self.snapshot_state())

    def cancel_task(self, task_id: int) -> None:
        self._cancelled_ids.add(task_id)
        self._manual_predownload_ids = [tid for tid in self._manual_predownload_ids if tid != task_id]
        self.review.clear_task(task_id)

        coro = self._cancellable_coros.get(task_id)
        if coro is not None and not coro.done():
            target_loop = self._loop
            if target_loop is not None and not target_loop.is_closed():
                try:
                    current_loop = asyncio.get_running_loop()
                except RuntimeError:
                    current_loop = None
                if current_loop is not target_loop:
                    target_loop.call_soon_threadsafe(coro.cancel)
                else:
                    coro.cancel()
            else:
                coro.cancel()

        if not self.is_task_running(task_id):
            task = self.db.get_task(task_id)
            if task and task["status"] in ("awaiting_review", "ready_to_download", "ready_to_upload"):
                self._mark_cancelled(task_id)
                self.wake()
                self.publish("state", self.snapshot_state())
                return

        self.wake()
        self.publish("refresh", {"task_id": task_id})

    def pause_review_countdown(self, task_id: int) -> bool:
        task = self.db.get_task(task_id)
        if self.review.task_id != task_id and (not task or task["status"] != "awaiting_review"):
            return False
        self.review.pause(task_id)
        self._signal_event(self._review_wake)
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
        if task["status"] != "awaiting_review":
            raise ValueError(f"任务当前状态为 {task['status']}，已不在待审核队列中")

        updates: dict[str, Any] = {}
        if title is not None:
            updates["review_title"] = title.strip()[:80]
        if description is not None:
            updates["review_description"] = description[:2000]
        if tags is not None:
            updates["review_tags"] = filter_valid_tags(tags)
        if tid is not None:
            fallback_tid = int(self.db.get_settings().get("fallback_tid", DEFAULT_FALLBACK_TID))
            updates["review_tid"] = validate_tid(tid, fallback_tid)

        self.review.clear_task(task_id)
        if action == "skip":
            self._manual_predownload_ids = [tid for tid in self._manual_predownload_ids if tid != task_id]
            updates.update({"status": "skipped", "finished_at": now_iso()})
            task = self.db.update_task(task_id, **updates)
        elif action == "cancel":
            self._manual_predownload_ids = [tid for tid in self._manual_predownload_ids if tid != task_id]
            if updates:
                self.db.update_task(task_id, **updates)
            self._mark_cancelled(task_id)
            task = self.db.get_task(task_id)
        elif action == "approve":
            updates.update({"status": "ready_to_download", "reviewed": True})
            task = self.db.update_task(task_id, **updates)

        self.wake()
        self.publish("refresh", {"task_id": task_id})
        self.publish("state", self.snapshot_state())
        return task

    def batch_submit_reviews(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Apply multiple review decisions with one consolidated wake + SSE broadcast."""
        succeeded: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        fallback_tid = int(self.db.get_settings().get("fallback_tid", DEFAULT_FALLBACK_TID))

        for entry in items:
            task_id = int(entry["task_id"])
            action = str(entry.get("action") or "approve")
            task = self.db.get_task(task_id)
            if not task:
                failed.append({"task_id": task_id, "error": "任务不存在"})
                continue
            if task["status"] != "awaiting_review":
                failed.append({"task_id": task_id, "error": f"任务状态为 {task['status']}"})
                continue

            updates: dict[str, Any] = {}
            if entry.get("title") is not None:
                updates["review_title"] = str(entry["title"]).strip()[:80]
            if entry.get("description") is not None:
                updates["review_description"] = str(entry["description"])[:2000]
            if entry.get("tags") is not None:
                updates["review_tags"] = filter_valid_tags(entry["tags"])
            if entry.get("tid") is not None:
                updates["review_tid"] = validate_tid(entry["tid"], fallback_tid)

            self.review.clear_task(task_id)
            if action == "skip":
                self._manual_predownload_ids = [tid for tid in self._manual_predownload_ids if tid != task_id]
                updates.update({"status": "skipped", "finished_at": now_iso()})
                updated = self.db.update_task(task_id, **updates)
            elif action == "cancel":
                self._manual_predownload_ids = [tid for tid in self._manual_predownload_ids if tid != task_id]
                if updates:
                    self.db.update_task(task_id, **updates)
                self._mark_cancelled(task_id)
                updated = self.db.get_task(task_id)
            else:
                updates.update({"status": "ready_to_download", "reviewed": True})
                updated = self.db.update_task(task_id, **updates)

            if updated:
                succeeded.append(updated)

        if succeeded:
            self.wake()
            self.publish("refresh", {})
            self.publish("state", self.snapshot_state())
        return {
            "ok": True,
            "processed_count": len(succeeded),
            "failed_count": len(failed),
            "tasks": succeeded,
            "failed": failed,
        }

    async def regenerate_ai_for_task(self, task_id: int) -> dict[str, Any]:
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "任务不存在"}
        if task["status"] != "awaiting_review":
            return {"ok": False, "error": f"任务当前状态为 {task['status']}，仅待审核任务可重新 AI 生成"}
        if task_id in self._regen_ids:
            return {"ok": False, "error": "该任务正在重新 AI 生成，请稍候"}

        self._regen_ids.add(task_id)
        try:
            self.pause_review_countdown(task_id)
            settings = self.db.get_settings()
            res = await async_rewrite_and_recommend(
                title=task["original_title"],
                description=task["original_description"],
                tags=task["original_tags"],
                options=AiOptions.from_settings(settings),
            )
            if not res.get("ok"):
                return res
            latest = self.db.get_task(task_id)
            if not latest or latest["status"] != "awaiting_review":
                return {"ok": False, "error": "任务已离开待审核状态，放弃写入生成结果"}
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
        finally:
            self._regen_ids.discard(task_id)

    def request_predownload(self, task_id: int) -> dict[str, Any] | None:
        """Manually queue a pending or ready_to_download task for immediate pre-download."""
        task = self.db.get_task(task_id)
        if not task:
            return None
        if task["status"] not in ("pending", "ready_to_download"):
            raise ValueError(f"任务当前状态为 {task['status']}，仅待处理或待下载任务支持手动预下载")

        if task["status"] == "pending" and task["video_path"]:
            if self._has_valid_cached_media(task["video_path"], deep=False):
                return {
                    "ok": True,
                    "queued": False,
                    "already_downloaded": True,
                    "paused": self.paused,
                    "busy": self._stage_tasks["download"] is not None,
                    "task": task,
                }
            # Cached file was manually removed; clear stale video_path so it can be re-downloaded.
            task = self.db.update_task(task_id, video_path="") or task

        if task.get("next_retry_at"):
            task = self.db.update_task(task_id, next_retry_at=None) or task

        if task_id not in self._manual_predownload_ids:
            self._manual_predownload_ids.append(task_id)

        self._signal_event(self._download_wake)
        self.publish("state", self.snapshot_state())
        self.publish("refresh", {"task_id": task_id})
        return {
            "ok": True,
            "queued": True,
            "already_downloaded": False,
            "paused": self.paused,
            "busy": self._stage_tasks["download"] is not None,
            "task": task,
        }

    def cancel_predownload(self, task_id: int) -> bool:
        """Remove a task from the manual pre-download queue if it has not started downloading yet."""
        if task_id in self._manual_predownload_ids:
            self._manual_predownload_ids = [tid for tid in self._manual_predownload_ids if tid != task_id]
            self.publish("state", self.snapshot_state())
            return True
        return False

    # ---------- shared loop & progress helpers ----------

    async def _wait_event(self, ev: asyncio.Event, seconds: float) -> bool:
        """Wait for event or timeout. Returns True if woken by event, False if timed out."""
        ev.clear()
        try:
            await asyncio.wait_for(ev.wait(), timeout=seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def _run_stage_loop(
        self,
        label: str,
        wake: asyncio.Event,
        step: Callable[[], Awaitable[float | None]],
        *,
        pre_hook: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        logger.info("流水线 %s 已启动", label)
        while not self._stop_event.is_set():
            try:
                if pre_hook is not None:
                    await pre_hook()
                if self.paused:
                    await self._wait_event(wake, 1.5)
                    continue
                wait_sec = await step()
                if wait_sec is not None:
                    await self._wait_event(wake, wait_sec)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("%s 异常，2 秒后继续", label)
                await asyncio.sleep(2.0)

    def _set_progress(self, task_id: int, stage: str, percent: int, message: str) -> None:
        self._task_progress[task_id] = {
            "task_id": task_id,
            "stage": stage,
            "percent": percent,
            "message": message,
        }
        now = time.monotonic()
        prev = self._last_progress_pub.get(task_id)
        if prev is not None:
            prev_ts, prev_stage, prev_pct, prev_msg = prev
            is_boundary = stage != prev_stage or percent <= 0 or percent >= 98
            if not is_boundary:
                if prev_pct == percent and prev_msg == message:
                    return
                if (now - prev_ts) < self._PROGRESS_PUBLISH_INTERVAL:
                    return
        self._last_progress_pub[task_id] = (now, stage, percent, message)
        self.publish("state", self.snapshot_state())

    def _clear_progress(self, task_id: int) -> None:
        self._task_progress.pop(task_id, None)
        self._last_progress_pub.pop(task_id, None)
        self.publish("state", self.snapshot_state())

    def _is_cancelled(self, task_id: int) -> bool:
        return task_id in self._cancelled_ids

    async def _maybe_refresh_bilibili_cookie(self, settings: dict[str, Any], *, force: bool = False) -> None:
        if is_bilibili_upload_active():
            return
        now = time.monotonic()
        if not force and (now - self._last_bili_refresh_check) < self._BILI_REFRESH_INTERVAL:
            return
        self._last_bili_refresh_check = now
        try:
            await check_and_refresh_bilibili_cookie(
                cookies_dir=self.cookies_dir,
                proxy=settings.get("bilibili_proxy", ""),
            )
        except Exception as exc:
            logger.debug("跳过 B 站自动续期检查: %s", exc)

    # ---------- Stage 1: Preprocess (extract + AI rewrite) ----------

    async def _preprocess_step(self) -> float | None:
        settings = self.db.get_settings()
        if settings["require_review"]:
            if self.db.count_by_statuses(("awaiting_review",)) >= PREPROCESS_REVIEW_BUFFER:
                return 2.0
        else:
            downstream = self.db.count_by_statuses(("ready_to_download", "downloading", "ready_to_upload"))
            if downstream >= PREPROCESS_AUTO_BUFFER:
                return 2.0

        task = self.db.next_task_for_status("pending")
        if not task:
            return 2.0
        if task["id"] == self._stage_tasks["download"]:
            return 0.5

        await self._run_preprocess_one(task, settings)
        return None

    async def _preprocess_loop(self) -> None:
        await self._run_stage_loop("Stage 1 (预处理)", self._preprocess_wake, self._preprocess_step)

    async def _run_preprocess_one(self, task: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any] | None:
        task_id = task["id"]
        fresh = self.db.get_task(task_id)
        if not fresh or fresh["status"] != "pending":
            return None
        task = fresh
        self._stage_tasks["preprocess"] = task_id
        self._cancelled_ids.discard(task_id)
        yt_opts = YtDlpOptions.from_settings(settings, self.cookies_dir)
        try:
            # 1a. Extract metadata
            if not task["original_title"] and not task["reviewed"]:
                self.db.update_task(task_id, status="extracting", error="", error_kind="")
                self._set_progress(task_id, "extracting", 10, "正在提取 YouTube 元数据...")
                self.publish("refresh", {"task_id": task_id})

                meta = await extract_meta(
                    task["url"],
                    options=yt_opts,
                    cancel_check=lambda: self._is_cancelled(task_id),
                )
                if meta.get("cancelled") or self._is_cancelled(task_id):
                    if self._stop_event.is_set():
                        return None
                    self._mark_cancelled(task_id)
                    return None
                if not meta.get("ok"):
                    self._handle_failure(
                        task_id,
                        meta.get("error") or "元数据提取失败",
                        settings,
                        stage="extract",
                        retry_status="pending",
                    )
                    return None
                task = self.db.update_task(
                    task_id,
                    url=meta["url"],
                    original_title=meta["title"],
                    original_description=meta["description"],
                    original_tags=meta["tags"],
                    thumbnail_url=meta.get("thumbnail", ""),
                )

            # 1b. AI rewrite + TID recommendation (cancellable async task)
            if not task["review_title"] and not task["reviewed"]:
                self.db.update_task(task_id, status="rewriting")
                self._set_progress(task_id, "rewriting", 25, "AI 正在改写标题、简介、标签与分区...")
                self.publish("refresh", {"task_id": task_id})

                ai_coro = asyncio.create_task(
                    async_rewrite_and_recommend(
                        title=task["original_title"],
                        description=task["original_description"],
                        tags=task["original_tags"],
                        options=AiOptions.from_settings(settings),
                    )
                )
                self._cancellable_coros[task_id] = ai_coro
                try:
                    ai_res = await ai_coro
                except asyncio.CancelledError:
                    if self._stop_event.is_set():
                        raise
                    self._mark_cancelled(task_id)
                    return None
                finally:
                    self._cancellable_coros.pop(task_id, None)

                if self._is_cancelled(task_id):
                    if self._stop_event.is_set():
                        return None
                    self._mark_cancelled(task_id)
                    return None
                if not ai_res.get("ok"):
                    self._handle_failure(
                        task_id,
                        ai_res.get("error") or "AI 改写失败",
                        settings,
                        stage="ai",
                        retry_status="pending",
                    )
                    return None
                task = self.db.update_task(
                    task_id,
                    review_title=ai_res["title"],
                    review_description=ai_res["description"],
                    review_tags=ai_res["tags"],
                    review_tid=ai_res["tid"],
                    tid_reason=ai_res.get("tid_reason", ""),
                )

            # 1c. Route to awaiting_review or ready_to_download
            if (settings["require_review"] or task["status"] == "awaiting_review") and not task["reviewed"]:
                task = self.db.update_task(task_id, status="awaiting_review")
                self._review_wake.set()
            else:
                task = self.db.update_task(task_id, status="ready_to_download", reviewed=True)
                self._download_wake.set()

            self.publish("refresh", {"task_id": task_id})
            return task
        finally:
            self._stage_tasks["preprocess"] = None
            self._cancelled_ids.discard(task_id)
            self._clear_progress(task_id)

    # ---------- Stage 2: Review Countdown ----------

    async def _review_step(self) -> float | None:
        head = self.db.next_awaiting_review()
        if not head:
            if self.review.reset():
                self.publish("state", self.snapshot_state())
            return 1.5

        head_id = head["id"]
        timeout_sec = int(self.db.get_settings()["review_timeout_seconds"])
        if self.review.attach(head_id, timeout_sec):
            self.publish("state", self.snapshot_state())

        if timeout_sec <= 0:
            return 1.5
        if self.review.is_paused(head_id):
            return 1.0

        # Backpressure for auto-approve: avoid auto-approving backlog while previous approved task
        # hasn't even been picked up for download yet. (Manual UI approval is always unrestricted.)
        if self.db.count_by_statuses(("ready_to_download",)) >= 1:
            if self.review.set_waiting_downstream(True):
                self.publish("state", self.snapshot_state())
            return 1.0

        if self.review.set_waiting_downstream(False):
            self.publish("state", self.snapshot_state())

        woken = await self._wait_event(self._review_wake, 1.0)
        if woken or self.paused or self.review.is_paused(head_id):
            return None

        current = self.db.get_task(head_id)
        if not current or current["status"] != "awaiting_review":
            self.review.clear_task(head_id)
            return None

        expired = self.review.tick()
        self.publish("state", self.snapshot_state())
        if expired:
            self.db.update_task(head_id, status="ready_to_download", reviewed=True)
            self.review.clear_task(head_id)
            self._download_wake.set()
            self._preprocess_wake.set()
            self.publish("refresh", {"task_id": head_id})
            self.publish("state", self.snapshot_state())
        return None

    async def _review_loop(self) -> None:
        await self._run_stage_loop("Stage 2 (审核倒计时)", self._review_wake, self._review_step)

    # ---------- Stage 3: Pre-Download (auto toggle + manual per-task bypass) ----------

    def _is_in_cooldown(self) -> bool:
        return bool(self.cooldown_until and self.cooldown_until > datetime.now())

    @staticmethod
    def _has_valid_cached_media(raw_path: str | None, *, deep: bool = False) -> bool:
        """Check whether a cached video path and its matching cover file exist on disk."""
        cleaned = (raw_path or "").strip()
        if not cleaned:
            return False
        try:
            vpath = Path(cleaned)
            if deep:
                return bool(is_valid_video(vpath) and find_cover_for_video(vpath))
            return bool(vpath.is_file() and vpath.stat().st_size > 0 and find_cover_for_video(vpath))
        except OSError:
            return False

    def reconcile_missing_cached_media(self, *, deep: bool = True) -> dict[str, int]:
        """Verify cached media files on startup and demote or clear tasks whose files vanished."""
        requeued = 0
        cleared = 0
        for task in self.db.list_active_cached_media_tasks():
            if not task:
                continue
            task_id = task["id"]
            if self.is_task_running(task_id):
                continue
            raw_path = str(task.get("video_path") or "")
            if self._has_valid_cached_media(raw_path, deep=deep):
                continue
            if task["status"] == "ready_to_upload":
                next_status = "ready_to_download" if task.get("reviewed") else "pending"
                if self.db.demote_ready_to_upload_if_unchanged(
                    task_id,
                    expected_video_path=raw_path,
                    next_status=next_status,
                ):
                    logger.warning(
                        "任务 #%d 缓存视频或封面已丢失（%s），已退回 %s",
                        task_id,
                        raw_path or "空路径",
                        next_status,
                    )
                    requeued += 1
            elif raw_path:
                self.db.update_task(task_id, video_path="")
                logger.info("任务 #%d 失效预下载路径已清理（%s）", task_id, raw_path)
                cleared += 1
        return {"requeued": requeued, "cleared": cleared, "total": requeued + cleared}

    def _reconcile_ready_to_upload_files(self) -> int:
        """Fast runtime check ensuring buffered ready_to_upload files are still present on disk."""
        requeued = 0
        for task in self.db.list_by_statuses(("ready_to_upload",)):
            if not task:
                continue
            task_id = task["id"]
            if self.is_task_running(task_id):
                continue
            raw_path = str(task.get("video_path") or "")
            if self._has_valid_cached_media(raw_path, deep=False):
                continue
            next_status = "ready_to_download" if task.get("reviewed") else "pending"
            if self.db.demote_ready_to_upload_if_unchanged(
                task_id,
                expected_video_path=raw_path,
                next_status=next_status,
            ):
                logger.warning(
                    "任务 #%d 预下载缓存文件已丢失（%s），自动退回待下载队列",
                    task_id,
                    raw_path or "空路径",
                )
                requeued += 1
        return requeued

    def _pop_next_manual_predownload(self) -> dict[str, Any] | None:
        """Pick the earliest manually requested task currently eligible to download."""
        remaining: list[int] = []
        picked: dict[str, Any] | None = None
        dirty = False
        for tid in self._manual_predownload_ids:
            if picked is not None:
                remaining.append(tid)
                continue
            task = self.db.get_task(tid)
            if not task or task["status"] not in (
                "pending",
                "extracting",
                "rewriting",
                "awaiting_review",
                "ready_to_download",
            ):
                dirty = True
                continue
            if tid == self._stage_tasks["preprocess"] or tid == self._stage_tasks["upload"]:
                remaining.append(tid)
                continue
            if task["status"] in ("extracting", "rewriting", "awaiting_review"):
                # Keep queued so it downloads immediately once approved -> ready_to_download.
                remaining.append(tid)
                continue
            if task["status"] == "pending" and task["video_path"] and self._has_valid_cached_media(
                task["video_path"], deep=False
            ):
                dirty = True
                continue
            picked = task
            dirty = True
        if dirty:
            self._manual_predownload_ids = remaining
            self.publish("state", self.snapshot_state())
        return picked

    async def _download_step(self) -> float | None:
        # Manual per-task pre-download always takes precedence and bypasses PREDOWNLOAD_BUFFER & auto_predownload.
        manual_task = self._pop_next_manual_predownload()
        if manual_task is not None:
            await self._run_download_one(manual_task, self.db.get_settings())
            return None

        settings = self.db.get_settings()
        auto_predownload = bool(settings.get("auto_predownload", True))
        buffered = self.db.count_by_statuses(("ready_to_upload",))
        if buffered > 0:
            requeued = await asyncio.to_thread(self._reconcile_ready_to_upload_files)
            if requeued > 0:
                buffered = self.db.count_by_statuses(("ready_to_upload",))
                self.publish("refresh", {})

        if auto_predownload:
            if buffered >= PREDOWNLOAD_BUFFER:
                return 1.5
            # When RAM disk priority is enabled, keep peak RAM occupancy to a single video:
            # avoid overlapping a new pre-download while another video is still uploading.
            # Pre-downloading during cooldown is still allowed since the previous file was cleaned up.
            if settings.get("ramdisk_enabled") and self._stage_tasks["upload"] is not None:
                return 1.5
        else:
            # Auto pre-download off: only download just-in-time when upload stage is completely idle.
            if buffered > 0 or self._stage_tasks["upload"] is not None or self._is_in_cooldown():
                return 1.5

        task = self.db.next_task_for_status("ready_to_download")
        if not task:
            return 1.5
        await self._run_download_one(task, settings)
        return None

    async def _download_loop(self) -> None:
        await self._run_stage_loop(
            f"Stage 3 (预下载，缓冲上限={PREDOWNLOAD_BUFFER})",
            self._download_wake,
            self._download_step,
        )

    def _allowed_download_dirs(self, settings: dict[str, Any] | None = None) -> list[Path]:
        dirs: list[Path] = [self.downloads_dir]
        seen: set[Path] = set()
        for d in [self.downloads_dir, *self._known_download_dirs]:
            try:
                key = d.resolve()
            except OSError:
                key = d
            if key not in seen:
                seen.add(key)
                if d != self.downloads_dir:
                    dirs.append(d)
        cfg = settings if settings is not None else self.db.get_settings()
        ram_dir = normalize_ramdisk_path(str(cfg.get("ramdisk_path") or ""))
        if ram_dir is not None:
            try:
                ram_key = ram_dir.resolve()
            except OSError:
                ram_key = ram_dir
            if ram_key not in seen:
                seen.add(ram_key)
                dirs.append(ram_dir)
        return dirs

    def _resolve_cleanup_dir(self, video_path: str | Path, settings: dict[str, Any] | None = None) -> Path:
        try:
            resolved_video = Path(video_path).resolve()
        except OSError:
            return self.downloads_dir
        for root in self._allowed_download_dirs(settings):
            try:
                resolved_root = root.resolve()
                if resolved_video.is_relative_to(resolved_root):
                    return root
            except OSError:
                continue
        return self.downloads_dir

    async def _run_download_one(self, task: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any] | None:
        task_id = task["id"]
        fresh = self.db.get_task(task_id)
        if not fresh or fresh["status"] not in ("pending", "ready_to_download"):
            return None
        self._stage_tasks["download"] = task_id
        self._cancelled_ids.discard(task_id)
        try:
            task = self.db.get_task(task_id) or fresh
            is_pre_review = not bool(task["reviewed"])
            retry_status = "pending" if is_pre_review else "ready_to_download"
            valid_local = await asyncio.to_thread(
                self._has_valid_cached_media,
                task["video_path"],
                deep=True,
            )
            if not valid_local:
                self.db.update_task(task_id, status="downloading", error="", error_kind="")
                self._set_progress(task_id, "downloading", 0, "开始下载视频...")
                self.publish("refresh", {"task_id": task_id})
                self._review_wake.set()

                yt_opts = YtDlpOptions.from_settings(settings, self.cookies_dir)
                target_dir = self.downloads_dir
                use_ramdisk = False
                video_id = extract_video_id(task["url"])

                # Reuse an already-complete video in RAM disk or default disk if present.
                existing_anywhere: Path | None = None
                if video_id != "unknown":
                    for cand_dir in self._allowed_download_dirs(settings):
                        if cand_dir.exists():
                            found = await asyncio.to_thread(find_existing_video, video_id, cand_dir)
                            if found is not None:
                                existing_anywhere = found
                                target_dir = cand_dir
                                break

                if existing_anywhere is None and settings.get("ramdisk_enabled"):
                    ram_path = str(settings.get("ramdisk_path") or "")
                    probe_info = await asyncio.to_thread(
                        inspect_ramdisk_path,
                        ram_path,
                        default_downloads_dir=self.downloads_dir,
                        create_subdir=True,
                    )
                    if not probe_info["ok"] or probe_info["same_as_default"]:
                        reason = (
                            "内存盘路径与默认下载目录相同，使用默认目录"
                            if probe_info.get("same_as_default")
                            else f"内存盘不可用（{probe_info['message']}），自动回落本地硬盘"
                        )
                        logger.warning("任务 #%d %s", task_id, reason)
                    else:
                        self._set_progress(task_id, "downloading", 1, "正在预估视频体积以选择内存盘/硬盘...")
                        estimated_bytes = await estimate_download_size(
                            task["url"],
                            options=yt_opts,
                            cancel_check=lambda: self._is_cancelled(task_id),
                        )
                        if self._is_cancelled(task_id):
                            if self._stop_event.is_set():
                                return None
                            self._mark_cancelled(task_id)
                            return None
                        decision = await asyncio.to_thread(
                            choose_download_target,
                            default_dir=self.downloads_dir,
                            ramdisk_enabled=True,
                            ramdisk_path=ram_path,
                            ramdisk_max_video_mb=int(settings.get("ramdisk_max_video_mb", 2048)),
                            estimated_bytes=estimated_bytes,
                        )
                        target_dir = decision["target_dir"]
                        use_ramdisk = bool(decision["use_ramdisk"])
                        logger.info("任务 #%d 存储路由：%s", task_id, decision["reason"])
                        if use_ramdisk:
                            self._known_download_dirs.add(target_dir)
                            self._set_progress(task_id, "downloading", 2, "优先使用内存盘下载（零硬盘写入）...")
                        else:
                            self._set_progress(task_id, "downloading", 2, f"{decision['reason']}...")

                if not use_ramdisk and existing_anywhere is None:
                    ok_space, _free_bytes, space_msg = await asyncio.to_thread(
                        check_local_disk_space, self.downloads_dir
                    )
                    if not ok_space:
                        self.db.update_task(
                            task_id,
                            status=retry_status,
                            error=space_msg,
                            error_kind="disk_full",
                        )
                        self.pause(space_msg)
                        self.publish("refresh", {"task_id": task_id})
                        return None

                dl = await download_video(
                    task["url"],
                    downloads_dir=target_dir,
                    options=yt_opts,
                    timeout=settings["download_timeout_seconds"],
                    cancel_check=lambda: self._is_cancelled(task_id),
                    on_progress=lambda pct, msg: self._set_progress(task_id, "downloading", pct, msg),
                )

                # Runtime safety net: if RAM disk unexpectedly fills up mid-download/merge,
                # wipe partial files in RAM disk and seamlessly fall back to local disk.
                if (
                    use_ramdisk
                    and not dl.get("ok")
                    and not dl.get("cancelled")
                    and not self._is_cancelled(task_id)
                    and is_disk_full_error(str(dl.get("error") or ""))
                ):
                    if video_id != "unknown":
                        await asyncio.to_thread(
                            cleanup_media_by_id, video_id, target_dir, incomplete_only=False
                        )
                    logger.warning(
                        "任务 #%d 内存盘空间不足（%s），已清理临时文件并自动回落本地硬盘重试",
                        task_id,
                        dl.get("error"),
                    )
                    self._set_progress(task_id, "downloading", 0, "内存盘空间不足，自动回落本地硬盘重新下载...")
                    dl = await download_video(
                        task["url"],
                        downloads_dir=self.downloads_dir,
                        options=yt_opts,
                        timeout=settings["download_timeout_seconds"],
                        cancel_check=lambda: self._is_cancelled(task_id),
                        on_progress=lambda pct, msg: self._set_progress(task_id, "downloading", pct, msg),
                    )

                if dl.get("cancelled") or self._is_cancelled(task_id):
                    if self._stop_event.is_set():
                        return None
                    self._mark_cancelled(task_id)
                    return None
                if not dl.get("ok"):
                    self._handle_failure(
                        task_id,
                        dl.get("error") or "视频下载失败",
                        settings,
                        stage="download",
                        retry_status=retry_status,
                    )
                    return None
                task = self.db.update_task(task_id, video_path=dl["video_path"])
            else:
                self._set_progress(task_id, "downloading", 100, "检测到本地完整视频，跳过下载")

            if is_pre_review:
                task = self.db.update_task(task_id, status="pending")
            else:
                task = self.db.update_task(task_id, status="ready_to_upload")
                self._upload_wake.set()
            self._review_wake.set()
            self._preprocess_wake.set()
            self.publish("refresh", {"task_id": task_id})
            return task
        finally:
            self._stage_tasks["download"] = None
            self._cancelled_ids.discard(task_id)
            self._clear_progress(task_id)

    # ---------- Stage 4: Serial Upload + Cooldown ----------

    async def _upload_step(self) -> float | None:
        if self.cooldown_until:
            remaining = (self.cooldown_until - datetime.now()).total_seconds()
            if remaining > 0:
                sec = max(1, int(remaining))
                if sec != self._last_cooldown_sec:
                    self._last_cooldown_sec = sec
                    self.publish("state", self.snapshot_state())
                return min(1.0, remaining)
            self.cooldown_until = None
            self._last_cooldown_sec = None
            self._persist_runtime_state(cooldown_until="")
            self._download_wake.set()
            self.publish("state", self.snapshot_state())

        task = self.db.next_task_for_status("ready_to_upload")
        if not task:
            return 1.5
        await self._run_upload_one(task, self.db.get_settings())
        return None

    async def _upload_loop(self) -> None:
        await self._maybe_refresh_bilibili_cookie(self.db.get_settings(), force=True)
        await self._run_stage_loop(
            "Stage 4 (串行上传 + 冷却)",
            self._upload_wake,
            self._upload_step,
            pre_hook=lambda: self._maybe_refresh_bilibili_cookie(self.db.get_settings()),
        )

    async def _run_upload_one(self, task: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any] | None:
        task_id = task["id"]
        fresh = self.db.get_task(task_id)
        if not fresh or fresh["status"] != "ready_to_upload":
            return None
        self._stage_tasks["upload"] = task_id
        self._cancelled_ids.discard(task_id)
        try:
            task = self.db.get_task(task_id) or fresh
            if not await asyncio.to_thread(self._has_valid_cached_media, task["video_path"], deep=True):
                logger.warning("任务 #%d 本地缓存视频或封面已丢失，退回待下载队列", task_id)
                self.db.update_task(task_id, status="ready_to_download", video_path="")
                self._download_wake.set()
                self.publish("refresh", {"task_id": task_id})
                return None

            await self._maybe_refresh_bilibili_cookie(settings)
            self.db.update_task(task_id, status="uploading", error="", error_kind="")
            self._set_progress(task_id, "uploading", 0, "准备上传到 B 站...")
            self.publish("refresh", {"task_id": task_id})
            # Freeing the single ready_to_upload slot immediately lets Stage 3 pre-download the next video.
            self._download_wake.set()

            up = await upload_video(
                video_path=task["video_path"],
                title=task["review_title"] or task["original_title"],
                description=task["review_description"] or task["original_description"],
                tags=task["review_tags"] or task["original_tags"],
                tid=validate_tid(task["review_tid"], settings["fallback_tid"]),
                source_url=task["url"],
                cookies_dir=self.cookies_dir,
                proxy=settings["bilibili_proxy"],
                upload_line=settings.get("bilibili_upload_line", "auto"),
                cancel_check=lambda: self._is_cancelled(task_id),
                on_progress=lambda pct, msg: self._set_progress(task_id, "uploading", pct, msg),
            )
            if not up.get("ok"):
                if up.get("cancelled") or self._is_cancelled(task_id):
                    if self._stop_event.is_set():
                        return None
                    self._mark_cancelled(task_id)
                    await self._evacuate_ramdisk_on_failure(task_id)
                    return None
                self._handle_failure(
                    task_id,
                    up.get("error") or "B 站上传失败",
                    settings,
                    explicit_kind=up.get("error_kind"),
                    stage="upload",
                    retry_status="ready_to_upload",
                )
                await self._evacuate_ramdisk_on_failure(task_id)
                return None

            # Success! (Even if cancel raced with final submit, Bilibili already accepted the video.)
            done_task = self.db.update_task(
                task_id,
                status="done",
                bvid=up.get("bvid", ""),
                aid=up.get("aid", ""),
                error="",
                error_kind="",
                finished_at=now_iso(),
            )
            if settings["auto_cleanup_files"] and task["video_path"]:
                cleanup_root = self._resolve_cleanup_dir(task["video_path"], settings)
                removed = await asyncio.to_thread(cleanup_media_files, task["video_path"], cleanup_root)
                logger.info("上传完成，已清理本地文件: %s", removed)

            self._start_cooldown(settings)
            self._preprocess_wake.set()
            self._download_wake.set()
            self.publish("refresh", {"task_id": task_id})
            return done_task
        finally:
            self._stage_tasks["upload"] = None
            self._cancelled_ids.discard(task_id)
            self._clear_progress(task_id)
            self._download_wake.set()

    # ---------- Single-task end-to-end driver (reuses the exact same 4 pipeline stages) ----------

    async def process_one(self, task: dict[str, Any]) -> None:
        """Drive a single task sequentially through all 4 pipeline stages."""
        task_id = task["id"]
        settings = self.db.get_settings()

        if task["status"] not in ("ready_to_download", "ready_to_upload") and not task["reviewed"]:
            task = await self._run_preprocess_one(task, settings)
            if not task:
                return

        if task["status"] == "awaiting_review" and not task["reviewed"]:
            while not self._stop_event.is_set():
                current = self.db.get_task(task_id)
                if not current or current["status"] != "awaiting_review":
                    task = current
                    break
                if self.paused:
                    await self._wait_event(self._review_wake, 0.2)
                    continue
                wait_sec = await self._review_step()
                if wait_sec is not None:
                    await self._wait_event(self._review_wake, min(wait_sec, 0.2))
            if not task or task["status"] != "ready_to_download":
                return
        elif task["reviewed"] and task["status"] == "pending":
            task = self.db.update_task(task_id, status="ready_to_download")

        if task["status"] == "ready_to_download":
            task = await self._run_download_one(task, settings)
            if not task:
                return

        if task["status"] == "ready_to_upload":
            await self._run_upload_one(task, settings)

    # ---------- cooldown, cleanup & error policy ----------

    def _start_cooldown(self, settings: dict[str, Any]) -> None:
        base_sec = max(60, int(settings["upload_interval_minutes"]) * 60)
        jitter = float(settings["jitter_ratio"])
        factor = random.uniform(max(0.1, 1.0 - jitter), 1.0 + jitter)
        delay = max(30, int(base_sec * factor))
        self.cooldown_until = datetime.now() + timedelta(seconds=delay)
        self._persist_runtime_state(cooldown_until=self.cooldown_until.isoformat(timespec="seconds"))
        logger.info("进入上传冷却期: %d 秒", delay)

    async def _evacuate_ramdisk_on_failure(self, task_id: int) -> None:
        task = self.db.get_task(task_id)
        if not task or task["status"] != "failed" or not task.get("video_path"):
            return
        moved = await asyncio.to_thread(
            move_media_to_local_disk,
            task["video_path"],
            default_dir=self.downloads_dir,
        )
        if moved:
            self.db.update_task(task_id, video_path=moved)
            logger.info("任务 #%d 上传失败，已将内存盘缓存迁移至本地硬盘：%s", task_id, moved)
            self.publish("refresh", {"task_id": task_id})

    def cleanup_orphan_media_files(self, *, dry_run: bool = False) -> dict[str, Any]:
        protected_ids: set[str] = set()
        for t in self.db.list_by_statuses(ACTIVE_STATUSES):
            if not t:
                continue
            vid = extract_video_id(t.get("url") or "")
            if vid != "unknown":
                protected_ids.add(vid)
            vpath = str(t.get("video_path") or "").strip()
            if vpath:
                protected_ids.add(Path(vpath).name.split(".", 1)[0])
        for t in self.db.list_by_statuses(("failed",)):
            if not t:
                continue
            vpath = str(t.get("video_path") or "").strip()
            if not vpath:
                continue
            vid = extract_video_id(t.get("url") or "")
            if vid != "unknown":
                protected_ids.add(vid)
            protected_ids.add(Path(vpath).name.split(".", 1)[0])
        return cleanup_orphan_media_in_dirs(
            self._allowed_download_dirs(),
            protected_ids=protected_ids,
            dry_run=dry_run,
        )

    def cleanup_task_files(self, task: dict[str, Any] | None, *, incomplete_only: bool = False) -> list[str]:
        if not task:
            return []
        settings = self.db.get_settings()
        removed: list[str] = []
        cleaned_roots: set[Path] = set()
        if task.get("video_path"):
            cleanup_root = self._resolve_cleanup_dir(task["video_path"], settings)
            removed.extend(
                cleanup_media_files(task["video_path"], cleanup_root, incomplete_only=incomplete_only)
            )
            try:
                cleaned_roots.add(cleanup_root.resolve())
            except OSError:
                cleaned_roots.add(cleanup_root)
        raw_vid = extract_video_id(task.get("url") or "")
        if raw_vid == "unknown":
            key = str(task.get("video_id") or "")
            if key.startswith("youtube:"):
                raw_vid = key.split(":", 1)[1]
        if raw_vid and raw_vid != "unknown":
            for root in self._allowed_download_dirs(settings):
                try:
                    root_key = root.resolve()
                except OSError:
                    root_key = root
                if root_key in cleaned_roots:
                    continue
                cleaned_roots.add(root_key)
                if root.exists():
                    removed.extend(cleanup_media_by_id(raw_vid, root, incomplete_only=incomplete_only))
        return removed

    def _mark_cancelled(self, task_id: int) -> None:
        task = self.db.get_task(task_id)
        removed = self.cleanup_task_files(task, incomplete_only=True)
        if removed:
            logger.info("取消任务 #%d，已清理未完成残留文件: %s", task_id, removed)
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
        stage: str | None = None,
        retry_status: str = "pending",
    ) -> None:
        kind = explicit_kind or classify_error(error, stage=stage)
        task = self.db.get_task(task_id)
        retry_count = int(task["retry_count"]) if task else 0

        if kind in ("fatal_auth", "fatal_yt_auth", "fatal_ai_auth"):
            self.db.update_task(
                task_id,
                status="failed",
                error=error,
                error_kind=kind,
                finished_at=now_iso(),
            )
            if kind == "fatal_yt_auth":
                self.pause(
                    f"检测到 YouTube 登录失效或人机验证风控，队列已自动暂停（请重新导入 YouTube Cookies 后恢复）：{error[:160]}"
                )
            elif kind == "fatal_ai_auth":
                self.pause(
                    f"检测到 AI 接口鉴权失败或余额不足，队列已自动暂停（请检查「设置 → AI 改写引擎」后恢复）：{error[:160]}"
                )
            else:
                self.pause(f"检测到 B 站登录失效或风控，队列已自动暂停：{error[:160]}")
            self.publish("refresh", {"task_id": task_id})
            return

        if kind == "transient" and retry_count < int(settings["max_retries"]):
            base_delay = int(settings["base_retry_delay"])
            delay = min(600, base_delay * (2 ** retry_count))
            next_at = (datetime.now() + timedelta(seconds=delay)).isoformat(timespec="seconds")
            self.db.update_task(
                task_id,
                status=retry_status,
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
