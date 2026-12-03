"""Lightweight native SQLite storage — single source of truth for tasks & settings."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import (
    ACTIVE_STATUSES,
    DB_PATH,
    DEFAULT_SETTINGS,
    HISTORY_STATUSES,
    RUNNING_STATUSES,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id TEXT NOT NULL,
    url TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'single',
    status TEXT NOT NULL DEFAULT 'pending',
    priority INTEGER NOT NULL DEFAULT 100,
    reviewed INTEGER NOT NULL DEFAULT 0,

    original_title TEXT NOT NULL DEFAULT '',
    original_description TEXT NOT NULL DEFAULT '',
    original_tags TEXT NOT NULL DEFAULT '[]',
    thumbnail_url TEXT NOT NULL DEFAULT '',

    review_title TEXT NOT NULL DEFAULT '',
    review_description TEXT NOT NULL DEFAULT '',
    review_tags TEXT NOT NULL DEFAULT '[]',
    review_tid INTEGER NOT NULL DEFAULT 171,
    tid_reason TEXT NOT NULL DEFAULT '',

    video_path TEXT NOT NULL DEFAULT '',
    bvid TEXT NOT NULL DEFAULT '',
    aid TEXT NOT NULL DEFAULT '',

    retry_count INTEGER NOT NULL DEFAULT 0,
    next_retry_at TEXT DEFAULT NULL,
    error TEXT NOT NULL DEFAULT '',
    error_kind TEXT NOT NULL DEFAULT '',

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT DEFAULT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_priority_id
    ON tasks(status, priority, id);

CREATE INDEX IF NOT EXISTS idx_tasks_video_id_status
    ON tasks(video_id, status);
"""

_TASK_COLUMNS = {
    "video_id", "url", "source_type", "status", "priority", "reviewed",
    "original_title", "original_description", "original_tags", "thumbnail_url",
    "review_title", "review_description", "review_tags", "review_tid", "tid_reason",
    "video_path", "bvid", "aid", "retry_count", "next_retry_at", "error", "error_kind",
    "created_at", "updated_at", "finished_at",
}

_JSON_LIST_COLS = {"original_tags", "review_tags"}


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _row_to_task(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    item["reviewed"] = bool(item.get("reviewed"))
    for col in _JSON_LIST_COLS:
        raw = item.get(col)
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                item[col] = parsed if isinstance(parsed, list) else []
            except json.JSONDecodeError:
                item[col] = []
    return item


def _clamp_settings(raw: dict[str, Any]) -> dict[str, Any]:
    merged = dict(DEFAULT_SETTINGS)
    merged.update(raw)

    def _int(key: str, lo: int, hi: int) -> int:
        try:
            v = int(merged[key])
        except (TypeError, ValueError):
            v = int(DEFAULT_SETTINGS[key])
        return max(lo, min(hi, v))

    def _float(key: str, lo: float, hi: float) -> float:
        try:
            v = float(merged[key])
        except (TypeError, ValueError):
            v = float(DEFAULT_SETTINGS[key])
        return round(max(lo, min(hi, v)), 2)

    merged["fallback_tid"] = _int("fallback_tid", 1, 9999)
    merged["require_review"] = bool(merged["require_review"])
    merged["review_timeout_seconds"] = _int("review_timeout_seconds", 0, 3600)
    merged["upload_interval_minutes"] = _int("upload_interval_minutes", 1, 120)
    merged["jitter_ratio"] = _float("jitter_ratio", 0.0, 1.0)
    merged["max_retries"] = _int("max_retries", 0, 10)
    merged["base_retry_delay"] = _int("base_retry_delay", 2, 300)
    merged["download_timeout_seconds"] = _int("download_timeout_seconds", 60, 14400)
    merged["auto_cleanup_files"] = bool(merged["auto_cleanup_files"])
    merged["default_batch_limit"] = _int("default_batch_limit", 0, 100000)
    for str_key in ("provider", "model_name", "api_key", "api_base_url", "proxy", "rewrite_prompt", "tid_prompt"):
        merged[str_key] = str(merged.get(str_key) or "").strip() if str_key != "rewrite_prompt" and str_key != "tid_prompt" else str(merged.get(str_key) or "")
    return merged


class Database:
    """Thin SQLite wrapper. Every method opens/commits cleanly with WAL mode."""

    def __init__(self, path: Path | str = DB_PATH) -> None:
        self.path = Path(path)

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    # ---------- settings ----------

    def get_settings(self) -> dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        loaded: dict[str, Any] = {}
        for row in rows:
            try:
                loaded[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                loaded[row["key"]] = row["value"]
        return _clamp_settings(loaded)

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        current = self.get_settings()
        filtered = {k: v for k, v in patch.items() if k in DEFAULT_SETTINGS}
        merged = _clamp_settings({**current, **filtered})
        ts = now_iso()
        with self.connect() as conn:
            for key in filtered:
                conn.execute(
                    """
                    INSERT INTO settings(key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (key, json.dumps(merged[key], ensure_ascii=False), ts),
                )
        return merged

    # ---------- tasks ----------

    def reset_interrupted_tasks(self) -> int:
        """Startup self-healing: return tasks stuck in running states back to pending."""
        ts = now_iso()
        placeholders = ",".join("?" for _ in RUNNING_STATUSES)
        with self.connect() as conn:
            cur = conn.execute(
                f"""
                UPDATE tasks
                SET status = 'pending', updated_at = ?
                WHERE status IN ({placeholders})
                """,
                (ts, *RUNNING_STATUSES),
            )
            return cur.rowcount

    def existing_video_ids(self, video_ids: list[str]) -> set[str]:
        if not video_ids:
            return set()
        dedup_statuses = (*ACTIVE_STATUSES, "done")
        s_ph = ",".join("?" for _ in dedup_statuses)
        v_ph = ",".join("?" for _ in video_ids)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT video_id FROM tasks WHERE video_id IN ({v_ph}) AND status IN ({s_ph})",
                (*video_ids, *dedup_statuses),
            ).fetchall()
        return {row["video_id"] for row in rows}

    def enqueue_items(
        self,
        items: list[tuple[str, str]],
        *,
        source_type: str = "single",
        fallback_tid: int = 171,
    ) -> dict[str, list]:
        """Insert (video_id, url) pairs, skipping duplicates already in queue or done."""
        unique_pairs: list[tuple[str, str]] = []
        seen_batch: set[str] = set()
        skipped: list[dict[str, str]] = []
        for vid, url in items:
            if vid in seen_batch:
                skipped.append({"video_id": vid, "url": url, "reason": "batch_duplicate"})
                continue
            seen_batch.add(vid)
            unique_pairs.append((vid, url))

        already = self.existing_video_ids([vid for vid, _ in unique_pairs])
        added: list[dict[str, Any]] = []
        ts = now_iso()

        with self.connect() as conn:
            for vid, url in unique_pairs:
                if vid in already:
                    skipped.append({"video_id": vid, "url": url, "reason": "already_exists"})
                    continue
                cur = conn.execute(
                    """
                    INSERT INTO tasks (
                        video_id, url, source_type, status, priority, review_tid, created_at, updated_at
                    ) VALUES (?, ?, ?, 'pending', 100, ?, ?, ?)
                    """,
                    (vid, url, source_type, fallback_tid, ts, ts),
                )
                row = conn.execute("SELECT * FROM tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
                added.append(_row_to_task(row))

        return {"added": added, "skipped": skipped}

    def insert_imported_history(self, records: list[dict[str, Any]]) -> dict[str, int]:
        """Idempotently import already-uploaded v1 records for deduplication & history."""
        if not records:
            return {"inserted": 0, "skipped": 0}
        existing = self.existing_video_ids([r["video_id"] for r in records])
        inserted = 0
        skipped = 0
        ts = now_iso()
        with self.connect() as conn:
            for rec in records:
                vid = rec["video_id"]
                if vid in existing:
                    skipped += 1
                    continue
                existing.add(vid)
                conn.execute(
                    """
                    INSERT INTO tasks (
                        video_id, url, source_type, status, reviewed,
                        original_title, review_title, review_description, review_tags, review_tid,
                        bvid, created_at, updated_at, finished_at
                    ) VALUES (?, ?, 'v1_import', 'done', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        vid,
                        rec["url"],
                        rec.get("original_title") or "",
                        rec.get("review_title") or rec.get("original_title") or "",
                        rec.get("review_description") or "",
                        json.dumps(rec.get("review_tags") or [], ensure_ascii=False),
                        int(rec.get("review_tid") or 171),
                        rec.get("bvid") or "",
                        rec.get("created_at") or ts,
                        ts,
                        rec.get("finished_at") or rec.get("created_at") or ts,
                    ),
                )
                inserted += 1
        return {"inserted": inserted, "skipped": skipped}

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return _row_to_task(row)

    def update_task(self, task_id: int, **fields: Any) -> dict[str, Any] | None:
        clean: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in _TASK_COLUMNS:
                continue
            if k in _JSON_LIST_COLS and not isinstance(v, str):
                clean[k] = json.dumps(v or [], ensure_ascii=False)
            elif k == "reviewed":
                clean[k] = 1 if v else 0
            else:
                clean[k] = v
        clean["updated_at"] = now_iso()
        sets = ", ".join(f"{k} = ?" for k in clean)
        with self.connect() as conn:
            conn.execute(f"UPDATE tasks SET {sets} WHERE id = ?", (*clean.values(), task_id))
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return _row_to_task(row)

    def next_runnable_task(self, current_iso: str | None = None) -> dict[str, Any] | None:
        """Pick an awaiting_review task first (e.g. after restart), else next due pending task."""
        now = current_iso or now_iso()
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM tasks
                WHERE status = 'awaiting_review'
                ORDER BY priority ASC, id ASC
                LIMIT 1
                """
            ).fetchone()
            if row is not None:
                return _row_to_task(row)

            row = conn.execute(
                """
                SELECT * FROM tasks
                WHERE status = 'pending'
                  AND (next_retry_at IS NULL OR next_retry_at <= ?)
                ORDER BY priority ASC, id ASC
                LIMIT 1
                """,
                (now,),
            ).fetchone()
        return _row_to_task(row)

    def list_queue(self) -> list[dict[str, Any]]:
        ph = ",".join("?" for _ in ACTIVE_STATUSES)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM tasks
                WHERE status IN ({ph})
                ORDER BY
                    CASE status
                        WHEN 'extracting' THEN 0
                        WHEN 'rewriting' THEN 0
                        WHEN 'awaiting_review' THEN 0
                        WHEN 'downloading' THEN 0
                        WHEN 'uploading' THEN 0
                        ELSE 1
                    END ASC,
                    priority ASC,
                    id ASC
                """,
                ACTIVE_STATUSES,
            ).fetchall()
        return [_row_to_task(r) for r in rows]

    def list_history(self, limit: int = 200, status_filter: str | None = None) -> list[dict[str, Any]]:
        if status_filter in HISTORY_STATUSES:
            statuses = (status_filter,)
        else:
            statuses = HISTORY_STATUSES
        ph = ",".join("?" for _ in statuses)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM tasks
                WHERE status IN ({ph})
                ORDER BY COALESCE(finished_at, updated_at) DESC, id DESC
                LIMIT ?
                """,
                (*statuses, limit),
            ).fetchall()
        return [_row_to_task(r) for r in rows]

    def pin_task(self, task_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MIN(priority) AS min_p FROM tasks WHERE status = 'pending'"
            ).fetchone()
            min_p = row["min_p"] if row and row["min_p"] is not None else 100
            new_p = min(min_p - 1, 99)
            conn.execute(
                "UPDATE tasks SET priority = ?, updated_at = ? WHERE id = ? AND status = 'pending'",
                (new_p, now_iso(), task_id),
            )
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return _row_to_task(updated)

    def retry_task(self, task_id: int) -> dict[str, Any] | None:
        return self.update_task(
            task_id,
            status="pending",
            error="",
            error_kind="",
            next_retry_at=None,
            finished_at=None,
            retry_count=0,
        )

    def delete_task(self, task_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    def clear_pending(self) -> int:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE status = 'pending'")
            return cur.rowcount
