"""Unit tests for DB, ytdlp helpers, AI helpers, error classification, and cookies."""
from __future__ import annotations

from pathlib import Path

from app.core.ai import _strip_json, filter_valid_tags, resolve_provider, rewrite_and_recommend
from app.core.cookies import parse_cookie_pairs, save_cookie, test_youtube_cookie as check_youtube_cookie
from app.core.upload import classify_error
from app.core.ytdlp import (
    classify_url,
    cleanup_media_files,
    extract_video_id,
    normalized_video_key,
    parse_progress_line,
)
from app.db import Database


def test_db_settings_and_clamping(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    db.init()
    s = db.get_settings()
    assert s["require_review"] is True
    assert s["review_timeout_seconds"] == 60
    assert s["default_batch_limit"] == 0

    updated = db.update_settings({
        "upload_interval_minutes": 999,
        "jitter_ratio": -5,
        "review_timeout_seconds": 0,
        "default_batch_limit": 500,
        "require_review": False,
        "unknown_field": "ignored",
    })
    assert updated["upload_interval_minutes"] == 120
    assert updated["jitter_ratio"] == 0.0
    assert updated["review_timeout_seconds"] == 0
    assert updated["default_batch_limit"] == 500
    assert updated["require_review"] is False
    assert "unknown_field" not in updated


def test_db_enqueue_dedup_and_self_healing(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    db.init()

    res1 = db.enqueue_items([
        ("youtube:abc123", "https://www.youtube.com/watch?v=abc123"),
        ("youtube:abc123", "https://www.youtube.com/watch?v=abc123"),
        ("youtube:xyz789", "https://www.youtube.com/watch?v=xyz789"),
    ])
    assert len(res1["added"]) == 2
    assert len(res1["skipped"]) == 1

    # Mark first task done -> should still be skipped on re-enqueue
    first_id = res1["added"][0]["id"]
    second_id = res1["added"][1]["id"]
    db.update_task(first_id, status="done", bvid="BV1xx")
    db.update_task(second_id, status="uploading")

    res2 = db.enqueue_items([
        ("youtube:abc123", "https://www.youtube.com/watch?v=abc123"),
        ("youtube:xyz789", "https://www.youtube.com/watch?v=xyz789"),
    ])
    assert len(res2["added"]) == 0
    assert len(res2["skipped"]) == 2

    # Startup self-healing resets interrupted running task back to pending
    recovered = db.reset_interrupted_tasks()
    assert recovered == 1
    assert db.get_task(second_id)["status"] == "pending"
    assert db.get_task(first_id)["status"] == "done"


def test_ytdlp_url_classification_and_id_sanitization():
    assert classify_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "single"
    assert classify_url("https://youtu.be/dQw4w9WgXcQ") == "single"
    assert classify_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ") == "single"
    assert classify_url("https://www.youtube.com/playlist?list=PL12345") == "playlist"
    assert classify_url("https://www.youtube.com/watch?v=66SUpE6BoDk&list=PLW5wOVk-AKkFPT7INlod1tg899BRHGhKK") == "playlist"
    assert classify_url("https://www.youtube.com/@mkbhd") == "channel"
    assert classify_url("https://www.youtube.com/channel/UC123") == "channel"

    assert extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10") == "dQw4w9WgXcQ"
    assert extract_video_id("https://youtube.com/shorts/AbC_123-x?feature=share") == "AbC_123-x"
    assert extract_video_id("https://youtu.be/bad*glob?x=1") == "badglob"
    assert normalized_video_key("https://youtu.be/dQw4w9WgXcQ") == "youtube:dQw4w9WgXcQ"


def test_ytdlp_progress_and_safe_cleanup(tmp_path: Path):
    parsed = parse_progress_line("[download]  42.8% of 100.00MiB at 5.20MiB/s ETA 00:12")
    assert parsed is not None
    assert parsed[0] == 42
    assert "5.20MiB/s" in parsed[1]

    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    vid = dl_dir / "abc123.mp4"
    cover = dl_dir / "abc123.webp"
    other = dl_dir / "other999.mp4"
    vid.write_bytes(b"video")
    cover.write_bytes(b"cover")
    other.write_bytes(b"keep")

    removed = cleanup_media_files(vid, dl_dir)
    assert set(removed) == {"abc123.mp4", "abc123.webp"}
    assert not vid.exists() and not cover.exists()
    assert other.exists()


def test_ai_helpers():
    tags = filter_valid_tags(["游戏", "bad tag!", "ESPorts", "游戏", "a" * 25, "2026"])
    assert len(tags) == 6
    assert tags[:3] == ["游戏", "ESPorts", "2026"]

    assert _strip_json("```json\n{\"title\": \"hi\"}\n```") == '{"title": "hi"}'
    key, base, model = resolve_provider("deepseek", "sk-1", "", "")
    assert key == "sk-1" and "deepseek" in base and model == "deepseek-chat"

    res = rewrite_and_recommend(
        title="Test", description="", tags=[],
        provider="deepseek", model_name="", api_key="", api_base_url="",
    )
    assert res["ok"] is False


def test_error_classification():
    assert classify_error("账号未登录 (-101)") == "fatal_auth"
    assert classify_error("触发风控验证码，请稍后再试") == "fatal_auth"
    assert classify_error("HTTP 429 Too Many Requests") == "transient"
    assert classify_error("Connection timed out") == "transient"
    assert classify_error("视频格式完全损坏") == "fatal"


def test_cookie_save_and_parse(tmp_path: Path):
    cdir = tmp_path / "cookies"
    netscape = "# Netscape\n.youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\tval123\n"
    res = save_cookie("youtube", "yt.txt", netscape, cdir)
    assert res["ok"] is True
    pairs = parse_cookie_pairs(Path(res["path"]))
    assert pairs["SAPISID"] == "val123"
    test_res = check_youtube_cookie(cdir)
    assert test_res["ok"] is True and test_res["state"] == "valid"


def test_extract_batch_urls_unlimited_and_capped(monkeypatch):
    import asyncio
    import json
    from app.core.cmd import CommandResult
    from app.core.ytdlp import extract_batch_urls

    captured_cmds: list[list[str]] = []

    async def fake_run(cmd, **kw):
        captured_cmds.append(cmd)
        payload = {"entries": [{"id": f"v{i}", "title": f"Title {i}"} for i in range(5)]}
        return CommandResult(0, json.dumps(payload).encode(), b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_run)

    res_all = asyncio.run(extract_batch_urls("https://www.youtube.com/playlist?list=PL1", limit=0))
    assert len(res_all) == 5
    assert "--playlist-end" not in captured_cmds[0]

    res_two = asyncio.run(extract_batch_urls("https://www.youtube.com/playlist?list=PL1", limit=2))
    assert len(res_two) == 2
    assert "--playlist-end" in captured_cmds[1]
