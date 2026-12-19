"""Lightweight native SQLite storage — single source of truth for tasks & settings."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import (
    ACTIVE_STATUSES,
    DB_PATH,
    DEFAULT_FALLBACK_TID,
    DEFAULT_SETTINGS,
    HISTORY_STATUSES,
    RUNNING_STATUSES,
    UPLOAD_LINE_OPTIONS,
    YOUTUBE_QUALITY_OPTIONS,
    validate_tid,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_state (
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

CREATE INDEX IF NOT EXISTS idx_tasks_status_finished_id
    ON tasks(status, finished_at, updated_at, id);
"""

FTS5_SCHEMA_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(
    review_title,
    original_title,
    video_id,
    bvid,
    error,
    content='tasks',
    content_rowid='id',
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS trg_tasks_ai AFTER INSERT ON tasks BEGIN
    INSERT INTO tasks_fts(rowid, review_title, original_title, video_id, bvid, error)
    VALUES (new.id, new.review_title, new.original_title, new.video_id, new.bvid, new.error);
END;

CREATE TRIGGER IF NOT EXISTS trg_tasks_ad AFTER DELETE ON tasks BEGIN
    INSERT INTO tasks_fts(tasks_fts, rowid, review_title, original_title, video_id, bvid, error)
    VALUES ('delete', old.id, old.review_title, old.original_title, old.video_id, old.bvid, old.error);
END;

CREATE TRIGGER IF NOT EXISTS trg_tasks_au
AFTER UPDATE OF review_title, original_title, video_id, bvid, error ON tasks BEGIN
    INSERT INTO tasks_fts(tasks_fts, rowid, review_title, original_title, video_id, bvid, error)
    VALUES ('delete', old.id, old.review_title, old.original_title, old.video_id, old.bvid, old.error);
    INSERT INTO tasks_fts(rowid, review_title, original_title, video_id, bvid, error)
    VALUES (new.id, new.review_title, new.original_title, new.video_id, new.bvid, new.error);
END;
"""

_COMPACT_QUEUE_TRIM_STATUSES = frozenset({"pending", "ready_to_download"})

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

    merged["fallback_tid"] = validate_tid(_int("fallback_tid", 1, 9999), DEFAULT_FALLBACK_TID)
    merged["require_review"] = bool(merged["require_review"])
    merged["review_timeout_seconds"] = _int("review_timeout_seconds", 0, 3600)
    merged["upload_interval_minutes"] = _int("upload_interval_minutes", 1, 120)
    merged["jitter_ratio"] = _float("jitter_ratio", 0.0, 1.0)
    merged["max_retries"] = _int("max_retries", 0, 10)
    merged["base_retry_delay"] = _int("base_retry_delay", 2, 300)
    merged["download_timeout_seconds"] = _int("download_timeout_seconds", 60, 14400)
    merged["auto_predownload"] = bool(merged["auto_predownload"])
    merged["auto_cleanup_files"] = bool(merged["auto_cleanup_files"])
    merged["ramdisk_enabled"] = bool(merged["ramdisk_enabled"])
    merged["ramdisk_max_video_mb"] = _int("ramdisk_max_video_mb", 128, 65536)
    merged["default_batch_limit"] = _int("default_batch_limit", 0, 100000)
    merged["pot_enabled"] = bool(merged["pot_enabled"])
    cookie_mode = str(merged.get("youtube_cookie_mode") or "auto").strip().lower()
    merged["youtube_cookie_mode"] = cookie_mode if cookie_mode in ("auto", "file_only", "none") else "auto"
    yt_quality = str(merged.get("youtube_quality") or "best").strip().lower()
    merged["youtube_quality"] = yt_quality if yt_quality in YOUTUBE_QUALITY_OPTIONS else "best"
    upload_line = str(merged.get("bilibili_upload_line") or "auto").strip().lower()
    merged["bilibili_upload_line"] = upload_line if upload_line in UPLOAD_LINE_OPTIONS else "auto"
    for str_key in (
        "provider", "model_name", "api_key", "api_base_url",
        "proxy", "bilibili_proxy", "ai_proxy", "pot_base_url",
        "ramdisk_path", "rewrite_prompt", "tid_prompt",
    ):
        merged[str_key] = (
            str(merged.get(str_key) or "").strip()
            if str_key not in ("rewrite_prompt", "tid_prompt")
            else str(merged.get(str_key) or "")
        )
    if not merged["pot_base_url"]:
        merged["pot_base_url"] = str(DEFAULT_SETTINGS["pot_base_url"])
    return merged


_EXISTING_CHUNK_SIZE = 500
_KV_TABLES = frozenset({"settings", "runtime_state"})


class Database:
    """Thin SQLite wrapper with reusable WAL connection and thread-safe transactions."""

    def __init__(self, path: Path | str = DB_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._settings_cache: dict[str, Any] | None = None
        self._fts5_enabled: bool = False

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA temp_store=MEMORY")
        self._conn = conn
        return conn

    def close(self) -> None:
        with self._lock:
            self._settings_cache = None
            if self._conn is not None:
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except Exception:
                    pass
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    @contextmanager
    def connect(self):
        with self._lock:
            conn = self._ensure_conn()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def init(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            try:
                had_fts = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks_fts'"
                ).fetchone() is not None
                conn.executescript(FTS5_SCHEMA_SQL)
                if not had_fts:
                    conn.execute("INSERT INTO tasks_fts(tasks_fts) VALUES('rebuild')")
                self._fts5_enabled = True
            except sqlite3.OperationalError:
                self._fts5_enabled = False

    # ---------- generic KV helpers ----------

    def _kv_get_all(self, table: str) -> dict[str, Any]:
        if table not in _KV_TABLES:
            raise ValueError(f"Unsupported KV table: {table}")
        with self.connect() as conn:
            rows = conn.execute(f"SELECT key, value FROM {table}").fetchall()
        loaded: dict[str, Any] = {}
        for row in rows:
            try:
                loaded[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                loaded[row["key"]] = row["value"]
        return loaded

    def _kv_upsert(self, table: str, items: dict[str, Any]) -> None:
        if table not in _KV_TABLES:
            raise ValueError(f"Unsupported KV table: {table}")
        if not items:
            return
        ts = now_iso()
        with self.connect() as conn:
            for key, val in items.items():
                conn.execute(
                    f"""
                    INSERT INTO {table}(key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (key, json.dumps(val, ensure_ascii=False), ts),
                )

    # ---------- settings ----------

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            if self._settings_cache is None:
                self._settings_cache = _clamp_settings(self._kv_get_all("settings"))
            return dict(self._settings_cache)

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self.get_settings()
            filtered = {k: v for k, v in patch.items() if k in DEFAULT_SETTINGS}
            merged = _clamp_settings({**current, **filtered})
            self._kv_upsert("settings", {k: merged[k] for k in filtered})
            self._settings_cache = dict(merged)
            return merged

    # ---------- runtime state ----------

    def get_runtime_state(self) -> dict[str, Any]:
        return self._kv_get_all("runtime_state")

    def set_runtime_state(self, patch: dict[str, Any]) -> None:
        self._kv_upsert("runtime_state", patch)

    # ---------- tasks ----------

    def reset_interrupted_tasks(self) -> int:
        """Startup self-healing: return interrupted running tasks to their safe resumable stage."""
        ts = now_iso()
        total = 0
        with self.connect() as conn:
            cur1 = conn.execute(
                """
                UPDATE tasks
                SET status = 'ready_to_upload', updated_at = ?
                WHERE status = 'uploading' AND reviewed = 1 AND video_path != ''
                """,
                (ts,),
            )
            total += cur1.rowcount

            cur2 = conn.execute(
                """
                UPDATE tasks
                SET status = 'ready_to_download', updated_at = ?
                WHERE status IN ('downloading', 'uploading') AND reviewed = 1
                """,
                (ts,),
            )
            total += cur2.rowcount

            placeholders = ",".join("?" for _ in RUNNING_STATUSES)
            cur3 = conn.execute(
                f"""
                UPDATE tasks
                SET status = 'pending', updated_at = ?
                WHERE status IN ({placeholders})
                """,
                (ts, *RUNNING_STATUSES),
            )
            total += cur3.rowcount
        return total

    def _existing_video_ids_in_conn(
        self,
        conn: sqlite3.Connection,
        video_ids: list[str],
        *,
        include_skipped: bool = False,
    ) -> set[str]:
        if not video_ids:
            return set()
        dedup_statuses = (*ACTIVE_STATUSES, "done", "skipped") if include_skipped else (*ACTIVE_STATUSES, "done")
        s_ph = ",".join("?" for _ in dedup_statuses)
        unique_ids = list(dict.fromkeys(video_ids))
        found: set[str] = set()
        for idx in range(0, len(unique_ids), _EXISTING_CHUNK_SIZE):
            chunk = unique_ids[idx : idx + _EXISTING_CHUNK_SIZE]
            v_ph = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT DISTINCT video_id FROM tasks WHERE video_id IN ({v_ph}) AND status IN ({s_ph})",
                (*chunk, *dedup_statuses),
            ).fetchall()
            found.update(row["video_id"] for row in rows)
        return found

    def existing_video_ids(
        self,
        video_ids: list[str],
        *,
        include_skipped: bool = False,
    ) -> set[str]:
        if not video_ids:
            return set()
        with self.connect() as conn:
            return self._existing_video_ids_in_conn(conn, video_ids, include_skipped=include_skipped)

    def enqueue_items(
        self,
        items: list[tuple[str, str]],
        *,
        source_type: str = "single",
        fallback_tid: int = DEFAULT_FALLBACK_TID,
        include_skipped: bool | None = None,
    ) -> dict[str, list]:
        """Insert (video_id, url) pairs atomically, skipping duplicates already in queue or done."""
        unique_pairs: list[tuple[str, str]] = []
        seen_batch: set[str] = set()
        skipped: list[dict[str, str]] = []
        for vid, url in items:
            if vid in seen_batch:
                skipped.append({"video_id": vid, "url": url, "reason": "batch_duplicate"})
                continue
            seen_batch.add(vid)
            unique_pairs.append((vid, url))

        check_skipped = (source_type in ("playlist", "channel")) if include_skipped is None else bool(include_skipped)
        added: list[dict[str, Any]] = []
        ts = now_iso()

        with self.connect() as conn:
            vids = [vid for vid, _ in unique_pairs]
            already_active_or_done = self._existing_video_ids_in_conn(conn, vids, include_skipped=False)
            already_skipped = (
                self._existing_video_ids_in_conn(conn, vids, include_skipped=True) - already_active_or_done
                if check_skipped
                else set()
            )
            for vid, url in unique_pairs:
                if vid in already_active_or_done:
                    skipped.append({"video_id": vid, "url": url, "reason": "already_exists"})
                    continue
                if vid in already_skipped:
                    skipped.append({"video_id": vid, "url": url, "reason": "already_skipped"})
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
                        validate_tid(rec.get("review_tid"), DEFAULT_FALLBACK_TID),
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

    def count_by_statuses(self, statuses: tuple[str, ...] | list[str]) -> int:
        if not statuses:
            return 0
        ph = ",".join("?" for _ in statuses)
        with self.connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM tasks WHERE status IN ({ph})",
                tuple(statuses),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def list_by_statuses(self, statuses: tuple[str, ...] | list[str]) -> list[dict[str, Any]]:
        """List tasks matching any of the given statuses ordered by priority and id."""
        if not statuses:
            return []
        ph = ",".join("?" for _ in statuses)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM tasks WHERE status IN ({ph}) ORDER BY priority ASC, id ASC",
                tuple(statuses),
            ).fetchall()
        return [_row_to_task(r) for r in rows]

    def list_active_cached_media_tasks(self) -> list[dict[str, Any]]:
        """List active tasks that are ready_to_upload or hold a non-empty cached video_path."""
        ph = ",".join("?" for _ in ACTIVE_STATUSES)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM tasks
                WHERE status IN ({ph})
                  AND (status = 'ready_to_upload' OR video_path != '')
                ORDER BY priority ASC, id ASC
                """,
                ACTIVE_STATUSES,
            ).fetchall()
        return [_row_to_task(r) for r in rows]

    def demote_ready_to_upload_if_unchanged(
        self,
        task_id: int,
        *,
        expected_video_path: str,
        next_status: str,
    ) -> bool:
        """Atomically demote a ready_to_upload task and clear video_path if unchanged."""
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                UPDATE tasks
                SET status = ?, video_path = '', updated_at = ?
                WHERE id = ? AND status = 'ready_to_upload' AND video_path = ?
                """,
                (next_status, ts, task_id, expected_video_path),
            )
        return cur.rowcount > 0

    def next_task_for_status(self, status: str, current_iso: str | None = None) -> dict[str, Any] | None:
        """Pick the highest-priority due task for a specific pipeline stage status."""
        now = current_iso or now_iso()
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM tasks
                WHERE status = ?
                  AND (next_retry_at IS NULL OR next_retry_at <= ?)
                ORDER BY priority ASC, id ASC
                LIMIT 1
                """,
                (status, now),
            ).fetchone()
        return _row_to_task(row)

    def next_awaiting_review(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM tasks
                WHERE status = 'awaiting_review'
                ORDER BY priority ASC, id ASC
                LIMIT 1
                """
            ).fetchone()
        return _row_to_task(row)

    def next_runnable_task(self, current_iso: str | None = None) -> dict[str, Any] | None:
        """Legacy helper: pick awaiting_review first, else next due pending task."""
        head = self.next_awaiting_review()
        if head is not None:
            return head
        return self.next_task_for_status("pending", current_iso)

    def list_queue(self, *, compact: bool = False) -> list[dict[str, Any]]:
        ph = ",".join("?" for _ in ACTIVE_STATUSES)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM tasks
                WHERE status IN ({ph})
                ORDER BY
                    CASE status
                        WHEN 'uploading' THEN 0
                        WHEN 'ready_to_upload' THEN 1
                        WHEN 'downloading' THEN 2
                        WHEN 'ready_to_download' THEN 3
                        WHEN 'awaiting_review' THEN 4
                        WHEN 'rewriting' THEN 5
                        WHEN 'extracting' THEN 6
                        ELSE 7
                    END ASC,
                    priority ASC,
                    id ASC
                """,
                ACTIVE_STATUSES,
            ).fetchall()
        items = [_row_to_task(r) for r in rows]
        if compact:
            for item in items:
                if item and item.get("status") in _COMPACT_QUEUE_TRIM_STATUSES:
                    had_desc = bool(item.get("original_description") or item.get("review_description"))
                    if had_desc:
                        item["original_description"] = ""
                        item["review_description"] = ""
                        item["details_loaded"] = False
        return items

    def _build_history_where(
        self,
        status_filter: str | None = None,
        query: str | None = None,
    ) -> tuple[str, list[Any]]:
        if status_filter in HISTORY_STATUSES:
            statuses = (status_filter,)
        else:
            statuses = HISTORY_STATUSES
        ph = ",".join("?" for _ in statuses)
        params: list[Any] = list(statuses)
        search_clause = ""
        cleaned_q = (query or "").strip()
        if cleaned_q:
            if self._fts5_enabled and len(cleaned_q) >= 3:
                fts_expr = '"' + cleaned_q.replace('"', '""') + '"'
                search_clause = " AND id IN (SELECT rowid FROM tasks_fts WHERE tasks_fts MATCH ?)"
                params.append(fts_expr)
            else:
                escaped = cleaned_q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                like = f"%{escaped}%"
                search_clause = (
                    " AND ("
                    "review_title LIKE ? ESCAPE '\\' OR "
                    "original_title LIKE ? ESCAPE '\\' OR "
                    "video_id LIKE ? ESCAPE '\\' OR "
                    "bvid LIKE ? ESCAPE '\\' OR "
                    "error LIKE ? ESCAPE '\\'"
                    ")"
                )
                params.extend([like, like, like, like, like])
        return f"status IN ({ph}){search_clause}", params

    def list_history_page(
        self,
        limit: int = 50,
        offset: int = 0,
        status_filter: str | None = None,
        query: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        safe_limit = max(1, int(limit))
        safe_offset = max(0, int(offset))
        where_sql, params = self._build_history_where(status_filter=status_filter, query=query)
        with self.connect() as conn:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM tasks WHERE {where_sql}",
                    tuple(params),
                ).fetchone()[0]
            )
            rows = conn.execute(
                f"""
                SELECT * FROM tasks
                WHERE {where_sql}
                ORDER BY COALESCE(finished_at, updated_at) DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                tuple([*params, safe_limit, safe_offset]),
            ).fetchall()
        return [_row_to_task(r) for r in rows], total

    def get_history_counts(self) -> dict[str, int]:
        """Return single-query aggregate counts for history statuses."""
        ph = ",".join("?" for _ in HISTORY_STATUSES)
        counts = {"all": 0, "done": 0, "failed": 0, "skipped": 0}
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT status, COUNT(*) AS cnt FROM tasks WHERE status IN ({ph}) GROUP BY status",
                HISTORY_STATUSES,
            ).fetchall()
        for row in rows:
            st = str(row["status"])
            cnt = int(row["cnt"])
            if st in counts:
                counts[st] = cnt
                counts["all"] += cnt
        return counts

    def list_history(
        self,
        limit: int = 200,
        status_filter: str | None = None,
        query: str | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        items, _ = self.list_history_page(
            limit=limit,
            offset=offset,
            status_filter=status_filter,
            query=query,
        )
        return items

    def pin_task(self, task_id: int) -> dict[str, Any] | None:
        pinnable = ("pending", "awaiting_review", "ready_to_download")
        with self.connect() as conn:
            target = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not target:
                return None
            st = target["status"]
            if st in pinnable:
                row = conn.execute(
                    "SELECT MIN(priority) AS min_p FROM tasks WHERE status = ?",
                    (st,),
                ).fetchone()
                min_p = row["min_p"] if row and row["min_p"] is not None else 100
                new_p = min(min_p - 1, 99)
                conn.execute(
                    "UPDATE tasks SET priority = ?, updated_at = ? WHERE id = ? AND status = ?",
                    (new_p, now_iso(), task_id, st),
                )
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return _row_to_task(updated)

    def _find_conflicting_task_in_conn(
        self,
        conn: sqlite3.Connection,
        video_id: str,
        exclude_id: int,
    ) -> sqlite3.Row | None:
        conflict_statuses = (*ACTIVE_STATUSES, "done")
        s_ph = ",".join("?" for _ in conflict_statuses)
        return conn.execute(
            f"""
            SELECT id, status, bvid FROM tasks
            WHERE video_id = ? AND id != ? AND status IN ({s_ph})
            ORDER BY CASE status WHEN 'done' THEN 0 ELSE 1 END ASC, id ASC
            LIMIT 1
            """,
            (video_id, exclude_id, *conflict_statuses),
        ).fetchone()

    def retry_task(self, task_id: int, *, re_review: bool = False) -> dict[str, Any] | None:
        ts = now_iso()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            task = _row_to_task(row)
            if not task:
                return None
            if task["status"] not in ("failed", "skipped"):
                raise ValueError(f"任务当前状态为 {task['status']}，仅失败或已跳过的任务支持重试")

            conflict = self._find_conflicting_task_in_conn(conn, task["video_id"], task_id)
            if conflict is not None:
                if conflict["status"] == "done":
                    raise ValueError(
                        f"该视频已成功上传（任务 #{conflict['id']}，{conflict['bvid'] or '已完成'}），为避免重复投稿已拦截重试"
                    )
                raise ValueError(
                    f"该视频已在队列中（任务 #{conflict['id']}，状态：{conflict['status']}），请勿重复重试"
                )

            next_status = "pending"
            next_reviewed = 1 if task.get("reviewed") else 0
            if re_review:
                next_reviewed = 0
                if task.get("review_title"):
                    next_status = "awaiting_review"
            elif task.get("reviewed"):
                # Skip metadata/AI/review; download stage will smart-skip if valid video+cover already exist.
                next_status = "ready_to_download"

            conn.execute(
                """
                UPDATE tasks
                SET status = ?, reviewed = ?, error = '', error_kind = '',
                    next_retry_at = NULL, finished_at = NULL, retry_count = 0, updated_at = ?
                WHERE id = ?
                """,
                (next_status, next_reviewed, ts, task_id),
            )
            refreshed = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return _row_to_task(refreshed)

    def batch_retry_tasks(
        self,
        task_ids: list[int],
        *,
        re_review: bool = False,
    ) -> list[dict[str, Any]]:
        """Reset multiple failed/skipped tasks in a single atomic SQLite transaction."""
        unique_ids = list(dict.fromkeys(int(i) for i in task_ids))
        if not unique_ids:
            return []
        ts = now_iso()
        updated_tasks: list[dict[str, Any]] = []
        activated_video_ids: set[str] = set()
        with self.connect() as conn:
            for tid in unique_ids:
                row = conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
                if not row:
                    continue
                task = _row_to_task(row)
                if not task or task["status"] not in ("failed", "skipped"):
                    continue
                vid = task["video_id"]
                if vid in activated_video_ids or self._find_conflicting_task_in_conn(conn, vid, tid) is not None:
                    continue
                next_status = "pending"
                next_reviewed = 1 if task.get("reviewed") else 0
                if re_review:
                    next_reviewed = 0
                    if task.get("review_title"):
                        next_status = "awaiting_review"
                elif task.get("reviewed"):
                    next_status = "ready_to_download"
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = ?, reviewed = ?, error = '', error_kind = '',
                        next_retry_at = NULL, finished_at = NULL, retry_count = 0, updated_at = ?
                    WHERE id = ?
                    """,
                    (next_status, next_reviewed, ts, tid),
                )
                activated_video_ids.add(vid)
                refreshed = conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
                if refreshed:
                    updated_tasks.append(_row_to_task(refreshed))
        return updated_tasks

    def delete_task(self, task_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    def delete_task_if_status(self, task_id: int, expected_status: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM tasks WHERE id = ? AND status = ?",
                (task_id, expected_status),
            )
            return cur.rowcount > 0

    def clear_pending(self) -> int:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE status = 'pending'")
            return cur.rowcount
