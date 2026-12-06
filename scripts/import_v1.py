"""Idempotent read-only migration from legacy d:\\BiliSync into BiliSync v2.

Imports:
1. Uploaded video history (for deduplication & history display)
2. AI / proxy / queue settings from api_config
3. Bilibili & YouTube cookies files

Never modifies anything inside the legacy v1 directory.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import COOKIES_DIR, DB_PATH, DEFAULT_FALLBACK_TID, ensure_dirs, validate_tid
from app.core.ytdlp import normalized_video_key
from app.db import Database


def _locate_v1_db(v1_dir: Path) -> Path | None:
    for candidate in (v1_dir / "data" / "yt2bili.db", v1_dir / "bilisync.db"):
        if candidate.is_file():
            return candidate
    return None


def _parse_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [str(x) for x in data if x]
    except json.JSONDecodeError:
        pass
    return []


def migrate_from_v1(
    v1_dir: Path,
    *,
    target_db_path: Path = DB_PATH,
    target_cookies_dir: Path = COOKIES_DIR,
    dry_run: bool = False,
) -> dict:
    summary = {
        "v1_db": "",
        "history_found": 0,
        "history_inserted": 0,
        "history_skipped": 0,
        "settings_migrated": False,
        "cookies_copied": [],
    }

    ensure_dirs(target_db_path.parent)
    db = Database(target_db_path)
    try:
        if not dry_run:
            db.init()

        # 1 & 2. Read legacy SQLite in strict read-only URI mode
        v1_db = _locate_v1_db(v1_dir)
        if v1_db:
            summary["v1_db"] = str(v1_db)
            uri = f"{v1_db.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True)
            conn.row_factory = sqlite3.Row
            try:
                tables = {
                    r["name"]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }

                if "video_tasks" in tables:
                    rows = conn.execute(
                        """
                        SELECT youtube_url, original_title, review_title, review_description,
                               review_tags_json, review_tid, upload_bvid, created_at, uploaded_at
                        FROM video_tasks
                        WHERE upload_status IN ('uploaded', 'success', 'done')
                           OR (upload_bvid IS NOT NULL AND TRIM(upload_bvid) != '')
                        ORDER BY id ASC
                        """
                    ).fetchall()
                    records = []
                    for r in rows:
                        url = (r["youtube_url"] or "").strip()
                        if not url:
                            continue
                        records.append({
                            "video_id": normalized_video_key(url),
                            "url": url,
                            "original_title": r["original_title"] or "",
                            "review_title": r["review_title"] or r["original_title"] or "",
                            "review_description": r["review_description"] or "",
                            "review_tags": _parse_tags(r["review_tags_json"]),
                            "review_tid": validate_tid(r["review_tid"], DEFAULT_FALLBACK_TID),
                            "bvid": (r["upload_bvid"] or "").strip(),
                            "created_at": str(r["created_at"] or ""),
                            "finished_at": str(r["uploaded_at"] or r["created_at"] or ""),
                        })
                    summary["history_found"] = len(records)
                    if not dry_run and records:
                        res = db.insert_imported_history(records)
                        summary["history_inserted"] = res["inserted"]
                        summary["history_skipped"] = res["skipped"]

                if "api_config" in tables:
                    cfg = conn.execute("SELECT * FROM api_config ORDER BY id ASC LIMIT 1").fetchone()
                    if cfg:
                        cfg_dict = dict(cfg)
                        patch = {
                            "provider": cfg_dict.get("provider") or "deepseek",
                            "model_name": cfg_dict.get("model_name") or "deepseek-chat",
                            "api_key": cfg_dict.get("api_key") or "",
                            "api_base_url": cfg_dict.get("api_base_url") or "",
                            "fallback_tid": cfg_dict.get("fallback_tid") or DEFAULT_FALLBACK_TID,
                            "upload_interval_minutes": cfg_dict.get("upload_interval_minutes") or 10,
                            "jitter_ratio": cfg_dict.get("jitter_ratio") if cfg_dict.get("jitter_ratio") is not None else 0.3,
                            "max_retries": cfg_dict.get("max_retries") if cfg_dict.get("max_retries") is not None else 3,
                            "base_retry_delay": cfg_dict.get("base_retry_delay") or 10,
                            "rewrite_prompt": cfg_dict.get("rewrite_prompt_template") or "",
                            "tid_prompt": cfg_dict.get("tid_prompt_template") or "",
                            "proxy": cfg_dict.get("proxy") or "",
                        }
                        summary["settings_migrated"] = True
                        if not dry_run:
                            db.update_settings(patch)
            finally:
                conn.close()
    finally:
        db.close()

    # 3. Copy cookies (read-only from v1)
    cookie_candidates = [
        (v1_dir / "cookies" / "bilibili.json", target_cookies_dir / "bilibili.json"),
        (v1_dir / "cookies" / "bilibili.txt", target_cookies_dir / "bilibili.txt"),
        (v1_dir / "cookies" / "youtube.txt", target_cookies_dir / "youtube.txt"),
    ]
    bili_copied = False
    for src, dst in cookie_candidates:
        if dst.name.startswith("bilibili.") and bili_copied:
            continue
        if src.is_file() and src.stat().st_size > 0:
            summary["cookies_copied"].append(src.name)
            if dst.name.startswith("bilibili."):
                bili_copied = True
            if not dry_run:
                target_cookies_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="从老项目 d:\\BiliSync 迁移历史、配置和 Cookies 到 BiliSync v2")
    parser.add_argument("--v1-dir", type=Path, default=Path(r"D:\BiliSync"), help="老项目目录路径")
    parser.add_argument("--dry-run", action="store_true", help="仅预演，不写入 v2")
    args = parser.parse_args()

    result = migrate_from_v1(args.v1_dir, dry_run=args.dry_run)
    prefix = "[DRY-RUN] " if args.dry_run else ""
    print(f"{prefix}老库路径: {result['v1_db'] or '(未找到)'}")
    print(f"{prefix}历史上传记录: 发现 {result['history_found']} 条，新增 {result['history_inserted']} 条，跳过重复 {result['history_skipped']} 条")
    print(f"{prefix}AI/代理/队列配置: {'已迁移' if result['settings_migrated'] else '未找到'}")
    print(f"{prefix}Cookies 文件: {', '.join(result['cookies_copied']) or '无'}")


if __name__ == "__main__":
    main()
