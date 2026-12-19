"""Unit tests for DB, ytdlp helpers, AI helpers, error classification, and cookies."""
from __future__ import annotations

from pathlib import Path

from app.config import validate_tid
from app.core.ai import _strip_json, filter_valid_tags, resolve_provider, rewrite_and_recommend
from app.core.cookies import (
    parse_cookie_pairs,
    save_bilibili_credential,
    save_cookie,
    test_youtube_cookie as check_youtube_cookie,
)
from app.core.pot import PotServerManager
from app.core.upload import classify_error
from app.core.ytdlp import (
    _format_ytdlp_error,
    build_ytdlp_cmd,
    classify_url,
    cleanup_media_by_id,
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
    tags = filter_valid_tags(["游戏", "bad tag!", "K-Pop", "ESPorts", "游戏", "a" * 25, "2026"])
    assert tags == ["游戏", "badtag", "KPop", "ESPorts", "a" * 20, "2026"]
    # Never pad with spam labels like 内容1
    assert filter_valid_tags(["直拍"]) == ["直拍"]
    assert filter_valid_tags(["!!!", "   "]) == ["视频"]

    # TID whitelist validation
    from app.config import BILIBILI_CATEGORIES, VALID_BILIBILI_TIDS

    all_tids = [int(c["tid"]) for cat in BILIBILI_CATEGORIES for c in cat["children"]]
    assert len(all_tids) == len(VALID_BILIBILI_TIDS)  # no duplicate tids
    for deprecated_or_pgc in (192, 194, 224, 225, 226, 37, 178, 179, 180, 185, 187, 145, 146, 147, 83, 153):
        assert deprecated_or_pgc not in VALID_BILIBILI_TIDS
    for modern_ugc in (250, 254, 241, 256, 259, 265, 266, 258, 249, 252, 253, 257):
        assert modern_ugc in VALID_BILIBILI_TIDS
    assert validate_tid(137, 171) == 137
    assert validate_tid("17", 171) == 17
    assert validate_tid(99999, 137) == 137
    assert validate_tid("invalid", 99999) == 171

    assert _strip_json("```json\n{\"title\": \"hi\"}\n```") == '{"title": "hi"}'
    key, base, model = resolve_provider("deepseek", "sk-1", "", "")
    assert key == "sk-1" and "deepseek" in base and model == "deepseek-chat"

    res = rewrite_and_recommend(
        title="Test", description="", tags=[],
        provider="deepseek", model_name="", api_key="", api_base_url="",
    )
    assert res["ok"] is False


def test_cleanup_incomplete_vs_full(tmp_path: Path, monkeypatch):
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    # Case A: only .part + orphan thumbnail (no valid video)
    part = dl_dir / "CD7tMtlkJE4.f401.mp4.part"
    thumb = dl_dir / "CD7tMtlkJE4.webp"
    part.write_bytes(b"partial")
    thumb.write_bytes(b"img")
    removed = cleanup_media_by_id("CD7tMtlkJE4", dl_dir, incomplete_only=True)
    assert set(removed) == {"CD7tMtlkJE4.f401.mp4.part", "CD7tMtlkJE4.webp"}
    assert not part.exists() and not thumb.exists()

    # Case B: valid video + cover + leftover .part
    vid = dl_dir / "good123.mp4"
    cov = dl_dir / "good123.webp"
    remnant = dl_dir / "good123.f140.m4a.part"
    vid.write_bytes(b"fullvideo")
    cov.write_bytes(b"cover")
    remnant.write_bytes(b"part")
    monkeypatch.setattr("app.core.ytdlp.check_has_video_track", lambda p: True)

    removed_inc = cleanup_media_by_id("good123", dl_dir, incomplete_only=True)
    assert removed_inc == ["good123.f140.m4a.part"]
    assert vid.exists() and cov.exists() and not remnant.exists()

    removed_all = cleanup_media_by_id("good123", dl_dir, incomplete_only=False)
    assert set(removed_all) == {"good123.mp4", "good123.webp"}
    assert not vid.exists() and not cov.exists()


def test_download_video_streams_stdout_with_newline(tmp_path: Path, monkeypatch):
    import asyncio
    from app.core.cmd import CommandResult
    from app.core.ytdlp import download_video

    dl_dir = tmp_path / "downloads"
    captured: dict = {}
    progress_events: list[tuple[int, str]] = []

    async def fake_run(cmd, **kw):
        captured["cmd"] = cmd
        captured["stream"] = kw.get("stream")
        on_line = kw.get("on_line")
        if on_line:
            await on_line("[download]  55.5% of 100.00MiB at 6.00MiB/s ETA 00:08")
        (dl_dir / "vid99.mp4").write_bytes(b"video")
        (dl_dir / "vid99.webp").write_bytes(b"cover")
        return CommandResult(0, b"", b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_run)
    monkeypatch.setattr("app.core.ytdlp.check_has_video_track", lambda p: True)

    res = asyncio.run(
        download_video(
            "https://youtu.be/vid99",
            downloads_dir=dl_dir,
            cookies_dir=tmp_path / "cookies",
            on_progress=lambda pct, msg: progress_events.append((pct, msg)),
        )
    )
    assert res["ok"] is True
    assert "--newline" in captured["cmd"]
    assert "-N" in captured["cmd"]
    assert "4" in captured["cmd"]
    assert captured["stream"] == "stdout"
    assert progress_events and progress_events[0][0] == 55


def test_error_classification():
    assert classify_error("账号未登录 (-101)") == "fatal_auth"
    assert classify_error("触发风控验证码，请稍后再试") == "fatal_auth"
    assert (
        classify_error(
            "ERROR: [youtube] abc: Sign in to confirm you’re not a bot. Use --cookies-from-browser or --cookies"
        )
        == "fatal_yt_auth"
    )
    assert classify_error("The provided YouTube account cookies are no longer valid") == "fatal_yt_auth"
    assert classify_error("HTTP 429 Too Many Requests") == "transient"
    assert classify_error("Connection timed out") == "transient"
    assert classify_error("视频格式完全损坏") == "fatal"


def test_format_ytdlp_error_gbk_and_bot_hint():
    raw_gbk = "ERROR: [youtube] vid1: Sign in to confirm you’re not a bot.".encode("gbk")
    formatted = _format_ytdlp_error(raw_gbk, "fallback")
    assert "you’re not a bot" in formatted
    assert "YouTube 登录态失效" in formatted


def test_cookie_save_and_parse(tmp_path: Path):
    cdir = tmp_path / "cookies"
    netscape = (
        "# Netscape HTTP Cookie File\n"
        "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\tlogin_tok\n"
        ".youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\tval123\n"
    )
    res = save_cookie("youtube", "yt.txt", netscape, cdir)
    assert res["ok"] is True
    pairs = parse_cookie_pairs(Path(res["path"]))
    assert pairs["LOGIN_INFO"] == "login_tok"
    assert pairs["SAPISID"] == "val123"
    test_res = check_youtube_cookie(cdir)
    assert test_res["ok"] is True and test_res["state"] == "valid"


def test_youtube_cookie_detects_rotated_and_expired_states(tmp_path: Path):
    # Case 1: Rotated cookies (only 3PSAPISID/3PSID left, LOGIN_INFO cleared by YouTube)
    cdir_rot = tmp_path / "rotated"
    rotated = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1999999999\t__Secure-3PAPISID\tval3p\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1999999999\t__Secure-3PSID\tsid3p\n"
    )
    save_cookie("youtube", "yt.txt", rotated, cdir_rot)
    res_rot = check_youtube_cookie(cdir_rot)
    assert res_rot["ok"] is False and res_rot["state"] == "expired"
    assert "LOGIN_INFO" in res_rot["error"]

    # Case 2: Expired LOGIN_INFO
    cdir_exp = tmp_path / "expired"
    expired = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1000000000\tLOGIN_INFO\told_login\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSAPISID\tval123\n"
    )
    save_cookie("youtube", "yt.txt", expired, cdir_exp)
    res_exp = check_youtube_cookie(cdir_exp)
    assert res_exp["ok"] is False and res_exp["state"] == "expired"

    # Case 3: Logged-out cookies only
    cdir_anon = tmp_path / "anon"
    anon = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tFALSE\t0\tPREF\ttz=Asia.Shanghai\n"
    )
    save_cookie("youtube", "yt.txt", anon, cdir_anon)
    res_anon = check_youtube_cookie(cdir_anon)
    assert res_anon["ok"] is False and res_anon["state"] == "invalid"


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


def test_build_ytdlp_cmd_cookie_modes_and_pot(tmp_path: Path):
    cdir = tmp_path / "cookies"
    # 1. Missing cookies + auto mode -> omits --cookies and --cookies-from-browser, includes PO Token url
    cmd_missing = build_ytdlp_cmd(
        url="https://youtu.be/abc",
        cookies_dir=cdir,
        cookie_mode="auto",
        pot_enabled=True,
        pot_base_url="http://127.0.0.1:4416",
    )
    assert "--cookies" not in cmd_missing
    assert "--cookies-from-browser" not in cmd_missing
    assert "youtubepot-bgutilhttp:base_url=http://127.0.0.1:4416" in cmd_missing

    # 2. Rotated/invalid youtube.txt + auto mode -> still omits --cookies
    rotated = "# Netscape\n.youtube.com\tTRUE\t/\tTRUE\t1999999999\t__Secure-3PAPISID\tval3p\n"
    save_cookie("youtube", "yt.txt", rotated, cdir)
    cmd_rot = build_ytdlp_cmd(url="https://youtu.be/abc", cookies_dir=cdir, cookie_mode="auto")
    assert "--cookies" not in cmd_rot

    # 3. file_only mode -> forces --cookies even if rotated
    cmd_force = build_ytdlp_cmd(url="https://youtu.be/abc", cookies_dir=cdir, cookie_mode="file_only")
    assert "--cookies" in cmd_force

    # 4. Valid youtube.txt + auto mode -> includes --cookies; none mode -> omits --cookies
    valid = (
        "# Netscape\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tLOGIN_INFO\tok_login\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSAPISID\tok_sid\n"
    )
    save_cookie("youtube", "yt.txt", valid, cdir)
    cmd_valid = build_ytdlp_cmd(url="https://youtu.be/abc", cookies_dir=cdir, cookie_mode="auto")
    assert "--cookies" in cmd_valid
    cmd_none = build_ytdlp_cmd(
        url="https://youtu.be/abc",
        cookies_dir=cdir,
        cookie_mode="none",
        pot_enabled=False,
    )
    assert "--cookies" not in cmd_none
    assert "youtube:fetch_pot=never" in cmd_none


def test_save_bilibili_credential_and_parse_refresh_token(tmp_path: Path):
    cdir = tmp_path / "cookies"
    res = save_bilibili_credential(
        sessdata="sess_abc",
        bili_jct="jct_xyz",
        dedeuserid="123456",
        buvid3="b3_val",
        buvid4="b4_val",
        ac_time_value="refresh_tok_999",
        cookies_dir=cdir,
    )
    assert res["ok"] is True
    assert res["has_refresh_token"] is True
    pairs = parse_cookie_pairs(Path(res["path"]))
    assert pairs["SESSDATA"] == "sess_abc"
    assert pairs["bili_jct"] == "jct_xyz"
    assert pairs["DedeUserID"] == "123456"
    assert pairs["buvid3"] == "b3_val"
    assert pairs["buvid4"] == "b4_val"
    assert pairs["ac_time_value"] == "refresh_tok_999"


def test_pot_manager_status_when_offline(monkeypatch):
    monkeypatch.setattr("app.core.pot.ping_pot_server", lambda *a, **kw: {"ok": False, "error": "refused"})
    mgr = PotServerManager(binary_name="definitely-not-installed-binary-xyz")
    st = mgr.status("http://127.0.0.1:4416")
    assert st["ok"] is False
    assert st["running"] is False
    assert st["binary_found"] is False


def test_db_existing_video_ids_large_batch_chunking(tmp_path: Path):
    db = Database(tmp_path / "chunk.db")
    db.init()
    db.enqueue_items([
        ("youtube:v0001", "https://youtu.be/v0001"),
        ("youtube:v1200", "https://youtu.be/v1200"),
    ])
    big_query = [f"youtube:v{i:04d}" for i in range(1300)]
    found = db.existing_video_ids(big_query)
    assert found == {"youtube:v0001", "youtube:v1200"}
    db.close()


def test_db_smart_self_healing_preserves_pipeline_stages(tmp_path: Path):
    db = Database(tmp_path / "heal.db")
    db.init()
    added = db.enqueue_items([
        ("youtube:t_up", "https://youtu.be/t_up"),
        ("youtube:t_dl", "https://youtu.be/t_dl"),
        ("youtube:t_ex", "https://youtu.be/t_ex"),
    ])["added"]
    t_up, t_dl, t_ex = added[0]["id"], added[1]["id"], added[2]["id"]
    db.update_task(t_up, status="uploading", reviewed=True, video_path="/tmp/t_up.mp4")
    db.update_task(t_dl, status="downloading", reviewed=True)
    db.update_task(t_ex, status="extracting", reviewed=False)

    recovered = db.reset_interrupted_tasks()
    assert recovered == 3
    assert db.get_task(t_up)["status"] == "ready_to_upload"
    assert db.get_task(t_dl)["status"] == "ready_to_download"
    assert db.get_task(t_ex)["status"] == "pending"
    db.close()


def test_bilibili_upload_network_guard_prevents_timeout_clobber():
    from bilibili_api import request_settings
    from app.core.bili_auth import (
        _configure_bili_network,
        bilibili_upload_network_guard,
        is_bilibili_upload_active,
    )

    assert is_bilibili_upload_active() is False
    with bilibili_upload_network_guard(proxy="http://up-proxy:8080", timeout=600.0):
        assert is_bilibili_upload_active() is True
        # Concurrent QR login / refresh tries to set timeout=20 and different proxy
        _configure_bili_network(proxy="http://other:9999", timeout=20.0)
        assert float(request_settings.get_timeout()) == 600.0
        assert request_settings.get_proxy() == "http://up-proxy:8080"

    assert is_bilibili_upload_active() is False
    _configure_bili_network(proxy="", timeout=20.0)
    assert float(request_settings.get_timeout()) == 20.0
    assert request_settings.get_proxy() == ""


def test_async_ai_client_reused_within_event_loop():
    import asyncio
    from app.core.ai import _get_async_client, close_ai_clients

    async def _check():
        c1 = _get_async_client("sk-test", "https://api.deepseek.com/v1", "")
        c2 = _get_async_client("sk-test", "https://api.deepseek.com/v1", "")
        c3 = _get_async_client("sk-test", "https://api.openai.com/v1", "")
        assert c1 is c2
        assert c1 is not c3
        await close_ai_clients()

    asyncio.run(_check())


def test_ai_custom_prompt_raw_json_braces_and_string_tags():
    from app.core.ai import _render_prompt_template

    tpl = '输出严格 JSON：{"title": "...", "tags": []}\n原标题：{title}\n简介：{description}\n标签：{tags}'
    rendered = _render_prompt_template(tpl, {"title": "My {Video}", "description": "Desc", "tags": "t1"})
    assert '{"title": "...", "tags": []}' in rendered
    assert "原标题：My {Video}" in rendered

    assert filter_valid_tags("游戏, 电竞、K-Pop") == ["游戏", "电竞", "KPop"]

    from app.config import DEFAULT_TID_PROMPT

    tid_rendered = _render_prompt_template(
        DEFAULT_TID_PROMPT,
        {
            "title": "Test Title",
            "description": "Test Desc",
            "tags": "Tag1、Tag2",
            "BILIBILI_TID_TABLE": "171: 电子竞技",
        },
    )
    assert '"tid":' in tid_rendered
    assert "171: 电子竞技" in tid_rendered
    assert "Test Title" in tid_rendered
    assert "{{" not in tid_rendered and "}}" not in tid_rendered


def test_ytdlp_flag_separator_cover_check_and_channel_normalization(tmp_path: Path, monkeypatch):
    import asyncio
    import json
    from app.core.cmd import CommandResult
    from app.core.ytdlp import download_video, extract_batch_urls

    cmd = build_ytdlp_cmd(url="https://youtu.be/abc", cookies_dir=tmp_path / "ck")
    assert cmd[-2:] == ["--", "https://youtu.be/abc"]

    # Missing cover after download must fail instead of returning ok=True
    dl_dir = tmp_path / "dl"

    async def fake_dl_no_cover(c, **kw):
        dl_dir.mkdir(parents=True, exist_ok=True)
        (dl_dir / "nocov1.mp4").write_bytes(b"video-only")
        return CommandResult(0, b"", b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_dl_no_cover)
    monkeypatch.setattr("app.core.ytdlp.check_has_video_track", lambda p: True)
    res = asyncio.run(download_video("https://youtu.be/nocov1", downloads_dir=dl_dir, cookies_dir=tmp_path / "ck"))
    assert res["ok"] is False
    assert "封面" in res["error"]

    # Channel normalization + private/deleted/nested playlist filtering
    seen_urls: list[str] = []

    async def fake_batch(c, **kw):
        seen_urls.append(c[-1])
        payload = {
            "entries": [
                {"id": "goodVid1234", "title": "Good Video"},
                {"id": "privVid1234", "title": "[Private video]"},
                {"id": "delVid12345", "title": "[Deleted video]"},
                {"id": "UCtab123456", "title": "Videos", "_type": "playlist"},
            ]
        }
        return CommandResult(0, json.dumps(payload).encode(), b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_batch)
    items1 = asyncio.run(extract_batch_urls("https://www.youtube.com/channel/UC123"))
    items2 = asyncio.run(extract_batch_urls("https://www.youtube.com/@mkbhd/streams"))
    assert seen_urls[0] == "https://www.youtube.com/channel/UC123/videos"
    assert seen_urls[1] == "https://www.youtube.com/@mkbhd/streams"
    assert items1 == [("youtube:goodVid1234", "https://www.youtube.com/watch?v=goodVid1234")]
    assert items2 == [("youtube:goodVid1234", "https://www.youtube.com/watch?v=goodVid1234")]


def test_classify_error_numeric_boundaries_and_source_url_limit():
    from app.core.upload import _normalize_source_url

    assert classify_error("视频 ID 1210019 处理失败，文件大小 4290MB，端口 8502") == "fatal"
    assert classify_error("B 站接口报错 code=21001") == "fatal_auth"
    assert classify_error("HTTP 502 Bad Gateway") == "transient"

    long_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&" + ("si=abcdef1234567890&" * 15)
    assert len(long_url) > 200
    normalized = _normalize_source_url(long_url)
    assert normalized == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert len(normalized) <= 200


def test_cookie_backup_format_switch_pruning_and_null_cookie_info(tmp_path: Path):
    cdir = tmp_path / "cookies"
    save_cookie("bilibili", "bilibili.txt", ".bilibili.com\tTRUE\t/\tFALSE\t0\tSESSDATA\told\n", cdir)
    # Switching from .txt to .json should back up the old .txt before removing it
    save_bilibili_credential(sessdata="s1", bili_jct="j1", cookies_dir=cdir)
    backups = list((cdir / "backups").glob("bilibili-*.*"))
    assert any(p.suffix == ".txt" for p in backups)

    # Saving many times should cap backup files at 5
    for i in range(8):
        save_bilibili_credential(sessdata=f"s{i}", bili_jct="j1", cookies_dir=cdir)
    assert len(list((cdir / "backups").glob("bilibili-*.*"))) <= 5

    # Null cookie_info in JSON should not raise AttributeError
    null_json = cdir / "null_info.json"
    null_json.write_text('{"cookie_info": null, "cookies": [{"name": "SESSDATA", "value": "ok"}]}', encoding="utf-8")
    assert parse_cookie_pairs(null_json)["SESSDATA"] == "ok"


def test_pot_manager_restarts_on_proxy_or_url_change(tmp_path: Path, monkeypatch):
    fake_bin = tmp_path / "bgutil-pot.exe"
    fake_bin.write_bytes(b"bin")

    spawned: list[dict] = []

    class FakeProc:
        def __init__(self, cmd, env):
            self.pid = 1000 + len(spawned)
            self.cmd = cmd
            self.env = env
            self.alive = True
            self.returncode = None

        def poll(self):
            return None if self.alive else 0

        def terminate(self):
            self.alive = False
            self.returncode = 0

        def wait(self, timeout=None):
            self.alive = False
            return 0

    def fake_popen(cmd, **kw):
        p = FakeProc(cmd, kw.get("env", {}))
        spawned.append({"proc": p, "cmd": cmd, "env": kw.get("env", {})})
        return p

    mgr = PotServerManager()
    monkeypatch.setattr(mgr, "find_binary", lambda: fake_bin)
    monkeypatch.setattr("app.core.pot.subprocess.Popen", fake_popen)
    monkeypatch.setattr(
        "app.core.pot.ping_pot_server",
        lambda url, timeout=1.5: {"ok": bool(spawned and spawned[-1]["proc"].alive and url.endswith(spawned[-1]["cmd"][-1]))},
    )

    mgr.start("http://127.0.0.1:4416", proxy="http://127.0.0.1:7890")
    assert len(spawned) == 1
    assert spawned[0]["env"]["HTTP_PROXY"] == "http://127.0.0.1:7890"

    # Changing proxy must restart managed sidecar with new proxy
    mgr.start("http://127.0.0.1:4416", proxy="http://127.0.0.1:7891")
    assert len(spawned) == 2
    assert spawned[0]["proc"].alive is False
    assert spawned[1]["env"]["HTTP_PROXY"] == "http://127.0.0.1:7891"

    # Changing port must restart managed sidecar on new port
    mgr.start("http://127.0.0.1:4417", proxy="http://127.0.0.1:7891")
    assert len(spawned) == 3
    assert spawned[1]["proc"].alive is False
    assert spawned[2]["cmd"][-1] == "4417"
    mgr.stop()


def test_upload_event_progress_and_consecutive_chunk_fail_reset(tmp_path: Path, monkeypatch):
    import asyncio
    from bilibili_api.video_uploader import VideoUploaderEvents
    from app.core.upload import upload_video

    from PIL import Image

    cdir = tmp_path / "cookies"
    save_bilibili_credential(sessdata="sess", bili_jct="jct", cookies_dir=cdir)
    vpath = tmp_path / "v1.mp4"
    cpath = tmp_path / "v1.png"
    vpath.write_bytes(b"mp4")
    Image.new("RGB", (2, 2), color=(255, 0, 0)).save(cpath)

    progress_log: list[tuple[int, str]] = []

    class FakeUploader:
        def __init__(self, pages, meta, cred):
            self.handlers = {}
            self.aborted = False

        def on(self, name):
            def deco(fn):
                self.handlers[name] = fn
                return fn
            return deco

        async def abort(self):
            self.aborted = True

        async def start(self):
            h = self.handlers["__ALL__"]
            # Real bilibili-api-python __ALL__ payload format: {"name": EVENT, "data": (payload,)}
            await h({"name": VideoUploaderEvents.PRE_CHUNK.value, "data": ({"chunk_number": 2, "total_chunk_count": 4},)})
            # 3 failures, then 1 success resets streak, then 3 more failures -> must NOT abort (streak < 5)
            for _ in range(3):
                await h({"name": VideoUploaderEvents.CHUNK_FAILED.value, "data": ({},)})
            await h({"name": VideoUploaderEvents.AFTER_CHUNK.value, "data": ({},)})
            for _ in range(3):
                await h({"name": VideoUploaderEvents.CHUNK_FAILED.value, "data": ({},)})
            assert self.aborted is False
            await h({"name": VideoUploaderEvents.PRE_COVER.value, "data": (None,)})
            await h({"name": VideoUploaderEvents.PRE_SUBMIT.value, "data": ({},)})
            return {"bvid": "BV1PROG", "aid": "42"}

    monkeypatch.setattr("bilibili_api.video_uploader.VideoUploader", FakeUploader)
    monkeypatch.setattr("app.core.bili_auth._configure_bili_network", lambda **kw: None)

    res = asyncio.run(
        upload_video(
            video_path=str(vpath),
            title="Title",
            description="Desc",
            tags=["标签"],
            tid=171,
            source_url="https://youtu.be/v1",
            cookies_dir=cdir,
            on_progress=lambda pct, msg: progress_log.append((pct, msg)),
        )
    )
    assert res["ok"] is True and res["bvid"] == "BV1PROG"
    pcts = [p for p, _ in progress_log]
    assert 50 in pcts
    assert 99 in pcts
    assert 100 in pcts


def test_shared_utils_options_event_bus_and_review_coordinator(tmp_path: Path):
    import asyncio
    from app.core.ai import AiOptions
    from app.core.utils import EventBus, build_proxy_env, maybe_await
    from app.core.ytdlp import YtDlpOptions
    from app.worker import ReviewCoordinator

    assert build_proxy_env("") is None
    env = build_proxy_env("http://127.0.0.1:7890")
    assert env is not None and env["HTTPS_PROXY"] == "http://127.0.0.1:7890"

    async def _check_async():
        assert await maybe_await(lambda x: x + 1, 2) == 3

        async def _coro(x: int) -> int:
            return x * 2

        assert await maybe_await(_coro, 4) == 8

        bus = EventBus(maxsize=2)
        q = bus.subscribe()
        bus.publish("e", {"n": 1})
        bus.publish("e", {"n": 2})
        bus.publish("e", {"n": 3})  # drops oldest (1)
        items = [q.get_nowait()["data"]["n"], q.get_nowait()["data"]["n"]]
        assert items == [2, 3]
        bus.unsubscribe(q)

    asyncio.run(_check_async())

    settings = {
        "proxy": "http://127.0.0.1:7890",
        "ai_proxy": "http://127.0.0.1:7891",
        "youtube_cookie_mode": "none",
        "pot_enabled": False,
        "pot_base_url": "http://127.0.0.1:4417",
        "provider": "openai",
        "model_name": "gpt-4o",
        "api_key": "sk-1",
        "api_base_url": "https://api.openai.com/v1",
        "fallback_tid": 17,
        "rewrite_prompt": "rp",
        "tid_prompt": "tp",
    }
    yt_opts = YtDlpOptions.from_settings(settings, tmp_path / "ck")
    assert yt_opts.proxy == "http://127.0.0.1:7890" and yt_opts.cookie_mode == "none" and yt_opts.pot_enabled is False
    ai_opts = AiOptions.from_settings(settings)
    assert ai_opts.provider == "openai" and ai_opts.fallback_tid == 17 and ai_opts.proxy == "http://127.0.0.1:7891"

    rc = ReviewCoordinator()
    assert rc.attach(10, 30) is True
    assert rc.remaining == 30
    assert rc.attach(10, 5) is True  # clamps downward when timeout shortened
    assert rc.remaining == 5
    rc.pause(10)
    assert rc.snapshot(queue_paused=False)["countdown_paused"] is True
    assert rc.tick() is False and rc.remaining == 4
    rc.clear_task(10)
    assert rc.task_id is None and rc.is_paused(10) is False


def test_settings_html_and_backend_parity():
    import re
    from app.config import BASE_DIR, DEFAULT_SETTINGS, WEB_DIR

    ts_keys_file = BASE_DIR / "frontend" / "src" / "types" / "settingsKeys.ts"
    ts_src = ts_keys_file.read_text(encoding="utf-8")
    frontend_keys = set(re.findall(r'"([a-z0-9_]+)"', ts_src))
    assert frontend_keys == set(DEFAULT_SETTINGS.keys())

    # Ensure built static assets exist for zero-Node runtime
    assert (WEB_DIR / "index.html").is_file()
    assert any((WEB_DIR / "assets").glob("index-*.js"))
    assert any((WEB_DIR / "assets").glob("index-*.css"))


def test_import_v1_idempotent_migration(tmp_path: Path):
    import sqlite3
    from scripts.import_v1 import migrate_from_v1

    v1_dir = tmp_path / "v1"
    (v1_dir / "data").mkdir(parents=True)
    (v1_dir / "cookies").mkdir(parents=True)
    (v1_dir / "cookies" / "youtube.txt").write_text("# Netscape\n", encoding="utf-8")

    v1_db = v1_dir / "data" / "yt2bili.db"
    conn = sqlite3.connect(str(v1_db))
    conn.executescript(
        """
        CREATE TABLE video_tasks (
            id INTEGER PRIMARY KEY,
            youtube_url TEXT,
            original_title TEXT,
            review_title TEXT,
            review_description TEXT,
            review_tags_json TEXT,
            review_tid INTEGER,
            upload_status TEXT,
            upload_bvid TEXT,
            created_at TEXT,
            uploaded_at TEXT
        );
        CREATE TABLE api_config (
            id INTEGER PRIMARY KEY,
            provider TEXT,
            model_name TEXT,
            api_key TEXT,
            api_base_url TEXT,
            fallback_tid INTEGER,
            upload_interval_minutes INTEGER,
            jitter_ratio REAL,
            max_retries INTEGER,
            base_retry_delay INTEGER,
            rewrite_prompt_template TEXT,
            tid_prompt_template TEXT,
            proxy TEXT
        );
        INSERT INTO video_tasks VALUES (
            1, 'https://youtu.be/migVid01', 'Orig', 'Rev', 'Desc', '["标签A"]', 99999,
            'uploaded', 'BV1MIG', '2026-01-01T00:00:00', '2026-01-01T00:05:00'
        );
        INSERT INTO api_config VALUES (
            1, 'deepseek', 'deepseek-chat', 'sk-old', 'https://api.deepseek.com/v1',
            17, 12, 0.25, 4, 15, 'rp', 'tp', 'http://127.0.0.1:7890'
        );
        """
    )
    conn.commit()
    conn.close()

    target_db = tmp_path / "v2" / "bilisync.db"
    target_ck = tmp_path / "v2" / "cookies"
    res1 = migrate_from_v1(v1_dir, target_db_path=target_db, target_cookies_dir=target_ck)
    assert res1["history_inserted"] == 1
    assert res1["settings_migrated"] is True
    assert "youtube.txt" in res1["cookies_copied"]

    # Re-running must be idempotent
    res2 = migrate_from_v1(v1_dir, target_db_path=target_db, target_cookies_dir=target_ck)
    assert res2["history_inserted"] == 0
    assert res2["history_skipped"] == 1

    db = Database(target_db)
    hist = db.list_history()
    assert len(hist) == 1
    assert hist[0]["review_tid"] == 171  # invalid legacy 99999 clamped to DEFAULT_FALLBACK_TID
    assert db.get_settings()["base_retry_delay"] == 15
    assert db.get_settings()["tid_prompt"] == "tp"
    db.close()


def test_upload_line_probe_parsing_ranking_and_demote(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from app.core.upload import (
        clear_line_probe_cache,
        demote_upload_line,
        parse_probe_lines,
        probe_upload_lines,
    )

    parsed = parse_probe_lines({
        "OK": 1,
        "lines": [
            {"os": "upos", "query": "probe_version=20250923&upcdn=qn&zone=cs", "probe_url": "//upos-cs-upcdnqn.bilivideo.com/OK"},
            {"os": "upos", "query": "probe_version=20250923&upcdn=ws&zone=cs", "probe_url": "//upos-cs-upcdnws.bilivideo.com/OK"},
            {"os": "upos", "query": "probe_version=20250923&upcdn=bldsa&zone=cs", "probe_url": "//upos-cs-upcdnbldsa.bilivideo.com/OK"},
            {"os": "upos", "query": "probe_version=20250923&upcdn=akbd&zone=cs", "probe_url": "//bb27c891csbd.aikobo.cn/OK"},
            {"os": "upos", "query": "probe_version=20250923&upcdn=bda2&zone=cs", "probe_url": "//upos-cs-upcdnbda2.bilivideo.com/OK"},
        ],
    })
    assert [x["upcdn"] for x in parsed] == ["bldsa", "akbd", "bda2"]
    assert parsed[0]["probe_version"] == 20250923
    assert parsed[0]["zone"] == "cs"

    # Empty/malformed payload falls back to healthy built-in defaults (no qn/ws/bda2)
    fallback = parse_probe_lines({})
    assert fallback[0]["upcdn"] == "bldsa"
    assert "bda2" not in [x["upcdn"] for x in fallback]

    class FakeProbeClient:
        async def request(self, method="", url="", data=b"", **kw):
            if method == "GET":
                return SimpleNamespace(
                    code=200,
                    json=lambda: {
                        "OK": 1,
                        "lines": [
                            {"os": "upos", "query": "probe_version=20250923&upcdn=bda2&zone=cs", "probe_url": "//upos-cs-upcdnbda2.bilivideo.com/OK"},
                            {"os": "upos", "query": "probe_version=20250923&upcdn=akbd&zone=cs", "probe_url": "//bb27c891csbd.aikobo.cn/OK"},
                            {"os": "upos", "query": "probe_version=20250923&upcdn=bldsa&zone=cs", "probe_url": "//upos-cs-upcdnbldsa.bilivideo.com/OK"},
                        ],
                    },
                )
            if "bda2" in url:
                raise TimeoutError("bda2 hung")
            if "aikobo" in url:
                await asyncio.sleep(0.08)
                return SimpleNamespace(code=200)
            await asyncio.sleep(0.01)
            return SimpleNamespace(code=200)

    clear_line_probe_cache()
    monkeypatch.setattr("bilibili_api.utils.network.get_client", lambda: FakeProbeClient())
    ranked = asyncio.run(probe_upload_lines(proxy="", force_refresh=True))
    assert [x["upcdn"] for x in ranked] == ["bldsa", "akbd"]

    # Demoting bldsa moves it behind akbd in cache
    demote_upload_line("", "bldsa")
    cached = asyncio.run(probe_upload_lines(proxy="", force_refresh=False))
    assert [x["upcdn"] for x in cached] == ["akbd", "bldsa"]
    clear_line_probe_cache()


def test_fast_uploader_sliding_window_monotonic_progress_and_failover(tmp_path: Path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from PIL import Image
    from app.core.upload import clear_line_probe_cache, upload_video

    cdir = tmp_path / "cookies"
    save_bilibili_credential(sessdata="sess", bili_jct="jct", cookies_dir=cdir)
    vpath = tmp_path / "clip.mp4"
    cpath = tmp_path / "clip.png"
    vpath.write_bytes(b"x" * 1000)
    Image.new("RGB", (2, 2), color=(0, 255, 0)).save(cpath)

    tried_upcdns: list[str] = []
    bldsa_chunk0_attempts = 0

    class FakeUpClient:
        async def request(self, method="", url="", params=None, data=None, **kw):
            nonlocal bldsa_chunk0_attempts
            params = params or {}
            if method == "GET" and "preupload" in url:
                upcdn = str(params.get("upcdn") or "bldsa")
                tried_upcdns.append(upcdn)
                ep = "//upos-cs-upcdnbda2.bilivideo.com" if upcdn == "bda2" else "//upos-cs-upcdnbldsa.bilivideo.com"
                return SimpleNamespace(
                    code=200,
                    json=lambda: {
                        "OK": 1,
                        "endpoint": ep,
                        "upos_uri": "upos://ugcfx/test.mp4",
                        "auth": "tok",
                        "chunk_size": 250,
                        "threads": 2,
                        "biz_id": 999,
                    },
                )
            if method == "POST" and "uploads" in params:
                return SimpleNamespace(code=200, json=lambda: {"OK": 1, "upload_id": "uid-1"})
            if method == "PUT":
                if "bda2" in url:
                    raise TimeoutError("bda2 stalled")
                if params.get("chunk") == "0":
                    bldsa_chunk0_attempts += 1
                    if bldsa_chunk0_attempts == 1:
                        return SimpleNamespace(code=503, utf8_text=lambda: "busy")
                return SimpleNamespace(code=200, utf8_text=lambda: "MULTIPART_PUT_SUCCESS")
            if method == "POST" and params.get("uploadId"):
                return SimpleNamespace(code=200, json=lambda: {"OK": 1, "key": "/n_test_key.mp4"})
            return SimpleNamespace(code=200, json=lambda: {"OK": 1})

    async def fake_probe(*, proxy="", force_refresh=False):
        return [
            {"os": "upos", "upcdn": "bda2", "probe_version": 20250923, "zone": "cs", "probe_url": "//upos-cs-upcdnbda2.bilivideo.com/OK"},
            {"os": "upos", "upcdn": "bldsa", "probe_version": 20250923, "zone": "cs", "probe_url": "//upos-cs-upcdnbldsa.bilivideo.com/OK"},
        ]

    async def fake_buvid_cookies(self):
        return {"SESSDATA": "sess"}

    async def fake_upload_cover(self):
        return "https://i0.hdslb.com/cover.png"

    async def fake_submit(self, videos, cover_url=""):
        assert videos[0]["filename"] == "n_test_key"
        return {"bvid": "BV1FAST", "aid": "777"}

    clear_line_probe_cache()
    fake_client = FakeUpClient()
    monkeypatch.setattr("app.core.bili_auth._configure_bili_network", lambda **kw: None)
    monkeypatch.setattr("app.core.upload.probe_upload_lines", fake_probe)
    monkeypatch.setattr("bilibili_api.utils.network.get_client", lambda: fake_client)
    monkeypatch.setattr("bilibili_api.video_uploader.get_client", lambda: fake_client)
    monkeypatch.setattr("bilibili_api.utils.network.Credential.get_buvid_cookies", fake_buvid_cookies)
    monkeypatch.setattr("bilibili_api.video_uploader.VideoUploader._upload_cover", fake_upload_cover)
    monkeypatch.setattr("bilibili_api.video_uploader.VideoUploader._submit", fake_submit)

    progress_log: list[tuple[int, str]] = []
    res = asyncio.run(
        upload_video(
            video_path=str(vpath),
            title="Fast Test",
            description="Desc",
            tags=["测试"],
            tid=171,
            source_url="https://youtu.be/fast1",
            cookies_dir=cdir,
            upload_line="auto",
            on_progress=lambda pct, msg: progress_log.append((pct, msg)),
        )
    )
    assert res["ok"] is True and res["bvid"] == "BV1FAST"
    # Should fail over automatically from bda2 -> bldsa
    assert tried_upcdns == ["bda2", "bldsa"]
    assert bldsa_chunk0_attempts == 2
    # Progress during bldsa upload must be monotonic (never drop backward after switching to bldsa)
    bldsa_pcts = [p for p, m in progress_log if "(bldsa)" in m]
    assert bldsa_pcts and bldsa_pcts == sorted(bldsa_pcts)


def test_db_upload_line_setting_clamping(tmp_path: Path):
    db = Database(tmp_path / "line.db")
    db.init()
    assert db.get_settings()["bilibili_upload_line"] == "auto"
    assert db.update_settings({"bilibili_upload_line": "BLDSA"})["bilibili_upload_line"] == "bldsa"
    assert db.update_settings({"bilibili_upload_line": "invalid_cdn"})["bilibili_upload_line"] == "auto"
    assert db.get_settings()["youtube_quality"] == "best"
    assert db.update_settings({"youtube_quality": "MP4_1080P"})["youtube_quality"] == "mp4_1080p"
    assert db.update_settings({"youtube_quality": "8k_ultra"})["youtube_quality"] == "best"
    db.close()


def test_ytdlp_resume_preservation_416_heal_and_resilience_flags(tmp_path: Path, monkeypatch):
    import asyncio
    from app.core.cmd import CommandResult
    from app.core.ytdlp import YtDlpOptions, download_video

    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    part_file = dl_dir / "resVid12345.f401.mp4.part"
    part_file.write_bytes(b"partial-bytes")

    seen_cmds: list[list[str]] = []
    part_existed_on_first_call: list[bool] = []

    async def fake_run(cmd, **kw):
        seen_cmds.append(cmd)
        if len(seen_cmds) == 1:
            # Must NOT delete .part before first attempt (allows --continue resume)
            part_existed_on_first_call.append(part_file.exists())
            return CommandResult(1, b"", b"ERROR: unable to download video data: HTTP Error 416: Requested range not satisfiable")
        # After 416 self-heal, .part must be removed before retry
        assert not part_file.exists()
        (dl_dir / "resVid12345.mp4").write_bytes(b"full-video")
        (dl_dir / "resVid12345.jpg").write_bytes(b"cover")
        return CommandResult(0, b"", b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_run)
    monkeypatch.setattr("app.core.ytdlp.check_has_video_track", lambda p: True)

    opts = YtDlpOptions(cookies_dir=tmp_path / "ck", quality="mp4_1080p")
    res = asyncio.run(download_video("https://youtu.be/resVid12345", downloads_dir=dl_dir, options=opts))
    assert res["ok"] is True
    assert part_existed_on_first_call == [True]
    assert len(seen_cmds) == 2

    cmd0 = seen_cmds[0]
    for flag in ("--continue", "--no-playlist", "--http-chunk-size", "10M", "--retries", "10", "--socket-timeout", "30", "--convert-thumbnails", "jpg", "--merge-output-format", "mp4"):
        assert flag in cmd0
    assert "youtube:fetch_pot=auto" in cmd0
    assert "youtube:fetch_pot=always" not in cmd0


def test_ytdlp_auto_cookie_fallback_on_bot_error_meta_and_download(tmp_path: Path, monkeypatch):
    import asyncio
    import json
    from app.core.cmd import CommandResult
    from app.core.ytdlp import YtDlpOptions, download_video, extract_meta

    cdir = tmp_path / "cookies"
    valid_cookie = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tLOGIN_INFO\tok_login\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSAPISID\tok_sid\n"
    )
    save_cookie("youtube", "yt.txt", valid_cookie, cdir)

    meta_cmds: list[list[str]] = []

    async def fake_meta_run(cmd, **kw):
        meta_cmds.append(cmd)
        if "--cookies" in cmd:
            return CommandResult(1, b"", b"ERROR: [youtube] botVid1: Sign in to confirm you're not a bot")
        payload = {"webpage_url": "https://www.youtube.com/watch?v=botVid1", "title": "Recovered", "description": "", "tags": []}
        return CommandResult(0, json.dumps(payload).encode(), b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_meta_run)
    opts = YtDlpOptions(cookies_dir=cdir, cookie_mode="auto", pot_enabled=True)
    meta_res = asyncio.run(extract_meta("https://www.youtube.com/watch?v=botVid1&list=RDbotVid1", options=opts))
    assert meta_res["ok"] is True and meta_res["title"] == "Recovered"
    assert len(meta_cmds) == 2
    assert "--cookies" in meta_cmds[0] and "--cookies" not in meta_cmds[1]
    assert "--no-playlist" in meta_cmds[0] and "--no-check-formats" in meta_cmds[0]
    assert "youtube:fetch_pot=always" not in meta_cmds[0]

    dl_dir = tmp_path / "dl"
    dl_cmds: list[list[str]] = []

    async def fake_dl_run(cmd, **kw):
        dl_cmds.append(cmd)
        if "--cookies" in cmd:
            return CommandResult(1, b"", b"ERROR: [youtube] botVid1: The provided YouTube account cookies are no longer valid")
        (dl_dir / "botVid1.mp4").write_bytes(b"video")
        (dl_dir / "botVid1.jpg").write_bytes(b"cover")
        return CommandResult(0, b"", b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_dl_run)
    monkeypatch.setattr("app.core.ytdlp.check_has_video_track", lambda p: True)
    dl_res = asyncio.run(download_video("https://youtu.be/botVid1", downloads_dir=dl_dir, options=opts))
    assert dl_res["ok"] is True
    assert len(dl_cmds) == 2
    assert "--cookies" in dl_cmds[0] and "--cookies" not in dl_cmds[1]


def test_ytdlp_multitrack_progress_and_cover_only_repair(tmp_path: Path, monkeypatch):
    import asyncio
    from app.core.cmd import CommandResult
    from app.core.ytdlp import _DownloadProgressTracker, download_video

    tracker = _DownloadProgressTracker()
    # yt-dlp converts thumbnails before_dl; this must NOT lock overall progress to 98%
    p0 = tracker.feed('[ThumbnailsConvertor] Converting thumbnail "vid.webp" to jpg')
    assert p0 is not None and p0[0] == 2 and "封面" in p0[1]
    assert tracker.feed("[download] Destination: vid.f401.mp4") is None
    p1 = tracker.feed("[download]  50.0% of 100.00MiB at 10.00MiB/s ETA 00:05")
    assert p1 is not None and p1[0] == 42 and "视频轨" in p1[1]
    p2 = tracker.feed("[download] 100.0% of 100.00MiB at 10.00MiB/s ETA 00:00")
    assert p2 is not None and p2[0] == 85
    assert tracker.feed("[download] Destination: vid.f140.m4a") is None
    p3 = tracker.feed("[download]  50.0% of 10.00MiB at 5.00MiB/s ETA 00:01")
    assert p3 is not None and p3[0] == 91 and "音频轨" in p3[1]
    p4 = tracker.feed("[Merger] Merging formats into \"vid.mp4\"")
    assert p4 is not None and p4[0] == 98 and "合并" in p4[1]

    # Existing valid video without cover -> fetches cover only without re-downloading video
    dl_dir = tmp_path / "dl"
    dl_dir.mkdir()
    existing = dl_dir / "covFix12345.mp4"
    existing.write_bytes(b"existing-valid-video")
    seen_cmds: list[list[str]] = []

    async def fake_cover_only(cmd, **kw):
        seen_cmds.append(cmd)
        (dl_dir / "covFix12345.jpg").write_bytes(b"jpg-cover")
        return CommandResult(0, b"", b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_cover_only)
    monkeypatch.setattr("app.core.ytdlp.check_has_video_track", lambda p: True)
    res = asyncio.run(download_video("https://youtu.be/covFix12345", downloads_dir=dl_dir, cookies_dir=tmp_path / "ck"))
    assert res["ok"] is True and res["skipped"] is True
    assert len(seen_cmds) == 1
    assert "--skip-download" in seen_cmds[0] and "--write-thumbnail" in seen_cmds[0]


def test_ai_tid_name_reconciliation_and_table_format(monkeypatch):
    import asyncio
    from app.config import (
        BILIBILI_CATEGORIES,
        BILIBILI_NAME_TO_TID,
        BILIBILI_TID_TABLE,
        lookup_tid_by_name,
        resolve_ai_tid,
    )
    from app.core.ai import AiOptions, async_rewrite_and_recommend

    # All leaf category names must be unique and formatted as 名称(ID)
    leaf_names = [c["name"] for cat in BILIBILI_CATEGORIES for c in cat["children"]]
    assert len(leaf_names) == len(BILIBILI_NAME_TO_TID)
    assert "音乐粉丝饭拍(266)" in BILIBILI_TID_TABLE
    assert "电台(267)" in BILIBILI_TID_TABLE

    # Name normalization & lookup
    assert lookup_tid_by_name("音乐粉丝饭拍") == 266
    assert lookup_tid_by_name("音乐 / 音乐粉丝饭拍") == 266
    assert lookup_tid_by_name("音乐粉丝饭拍(266)") == 266
    assert lookup_tid_by_name("「音乐粉丝饭拍分区」") == 266
    assert lookup_tid_by_name("mv") == 193
    assert lookup_tid_by_name("不存在的分区") is None

    # Reconciliation matrix
    assert resolve_ai_tid(266, "音乐粉丝饭拍", 137) == (266, "音乐粉丝饭拍", "")
    assert resolve_ai_tid(267, "音乐粉丝饭拍", 137) == (266, "音乐粉丝饭拍", "name_override")
    assert resolve_ai_tid(194, "音乐现场", 137) == (29, "音乐现场", "name_recovered")
    assert resolve_ai_tid(29, "", 137) == (29, "音乐现场", "")
    assert resolve_ai_tid(99999, "未知分区", 137) == (137, "明星综合", "fallback")

    # End-to-end async_rewrite_and_recommend (merged path): conflicting tid=267 vs name=音乐粉丝饭拍
    async def fake_llm_conflict(client, **kw):
        return {
            "title": "NewJeans 惠仁直拍",
            "description": "舞台直拍",
            "tags": ["NewJeans", "惠仁", "直拍"],
            "reason": "个人舞台直拍，适合音乐粉丝饭拍分区",
            "name": "音乐粉丝饭拍",
            "tid": 267,
        }, ""

    monkeypatch.setattr("app.core.ai._call_json_llm_async", fake_llm_conflict)
    monkeypatch.setattr("app.core.ai._get_async_client", lambda *a, **kw: object())

    res = asyncio.run(
        async_rewrite_and_recommend(
            title="NewJeans Hyein Fancam",
            description="",
            tags=[],
            options=AiOptions(provider="deepseek", api_key="sk-test", fallback_tid=137),
        )
    )
    assert res["ok"] is True
    assert res["tid"] == 266
    assert res["tid_name"] == "音乐粉丝饭拍"
    assert "音乐粉丝饭拍" in res["tid_reason"]

    # Custom 2-step path: invalid tid + unrecognized name -> fallback with explicit reason notice
    call_idx = {"n": 0}

    async def fake_llm_two_step(client, **kw):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return {"title": "改写标题", "description": "简介", "tags": ["标签"]}, ""
        return {"reason": "瞎编分区", "name": "不存在的分区", "tid": 99999}, ""

    monkeypatch.setattr("app.core.ai._call_json_llm_async", fake_llm_two_step)
    res2 = asyncio.run(
        async_rewrite_and_recommend(
            title="Raw",
            description="",
            tags=[],
            options=AiOptions(
                provider="deepseek",
                api_key="sk-test",
                fallback_tid=137,
                rewrite_prompt="改写：{title}",
            ),
        )
    )
    assert res2["ok"] is True
    assert res2["tid"] == 137
    assert res2["tid_name"] == "明星综合"
    assert "明星综合" in res2["tid_reason"]


def test_ramdisk_storage_helpers_and_size_estimation(tmp_path: Path, monkeypatch):
    from collections import namedtuple
    from app.core.storage import (
        choose_download_target,
        inspect_ramdisk_path,
        is_disk_full_error,
        normalize_ramdisk_path,
    )
    from app.core.ytdlp import _extract_estimated_bytes_from_meta

    # Settings defaults & clamping
    db = Database(tmp_path / "ram_settings.db")
    db.init()
    s0 = db.get_settings()
    assert s0["ramdisk_enabled"] is False
    assert s0["ramdisk_path"] == ""
    assert s0["ramdisk_max_video_mb"] == 2048

    s1 = db.update_settings({
        "ramdisk_enabled": True,
        "ramdisk_path": "  R:\\BiliSync  ",
        "ramdisk_max_video_mb": 32,
    })
    assert s1["ramdisk_enabled"] is True
    assert s1["ramdisk_path"] == "R:\\BiliSync"
    assert s1["ramdisk_max_video_mb"] == 128

    s2 = db.update_settings({"ramdisk_max_video_mb": 999999})
    assert s2["ramdisk_max_video_mb"] == 65536

    # Path normalization & disk-full detection
    assert normalize_ramdisk_path("") is None
    assert normalize_ramdisk_path("relative/folder") is None
    assert is_disk_full_error("ERROR: [Errno 28] No space left on device") is True
    assert is_disk_full_error("OSError: [WinError 112] 磁盘空间不足") is True
    assert is_disk_full_error("HTTP Error 403") is False

    # inspect_ramdisk_path on real temp dirs
    default_dir = tmp_path / "downloads"
    default_dir.mkdir()
    ram_dir = tmp_path / "ramdisk"
    info = inspect_ramdisk_path(str(ram_dir), default_downloads_dir=default_dir, create_subdir=True)
    assert info["ok"] is True
    assert info["writable"] is True
    assert info["same_as_default"] is False
    assert ram_dir.is_dir()

    same_info = inspect_ramdisk_path(str(default_dir), default_downloads_dir=default_dir)
    assert same_info["ok"] is True
    assert same_info["same_as_default"] is True

    bad_info = inspect_ramdisk_path("not_absolute_path", default_downloads_dir=default_dir)
    assert bad_info["ok"] is False

    # choose_download_target scenarios with mocked disk_usage (5 GiB total, 4.5 GiB free)
    Usage = namedtuple("Usage", ["total", "used", "free"])
    gib = 1024 ** 3
    monkeypatch.setattr(
        "app.core.storage.shutil.disk_usage",
        lambda p: Usage(5 * gib, int(0.5 * gib), int(4.5 * gib)),
    )

    # Disabled -> always default
    d_off = choose_download_target(
        default_dir=default_dir,
        ramdisk_enabled=False,
        ramdisk_path=str(ram_dir),
        ramdisk_max_video_mb=2048,
        estimated_bytes=500 * 1024 * 1024,
    )
    assert d_off["use_ramdisk"] is False
    assert d_off["target_dir"] == default_dir

    # Small video (1 GiB <= 2 GiB cap, 2.2x + 128M = 2.325 GiB <= 4.5 GiB free) -> RAM disk
    d_hit = choose_download_target(
        default_dir=default_dir,
        ramdisk_enabled=True,
        ramdisk_path=str(ram_dir),
        ramdisk_max_video_mb=2048,
        estimated_bytes=1 * gib,
    )
    assert d_hit["use_ramdisk"] is True
    assert d_hit["target_dir"] == ram_dir

    # Over single-video cap (2.5 GiB > 2 GiB cap) -> fallback to local disk
    d_cap = choose_download_target(
        default_dir=default_dir,
        ramdisk_enabled=True,
        ramdisk_path=str(ram_dir),
        ramdisk_max_video_mb=2048,
        estimated_bytes=int(2.5 * gib),
    )
    assert d_cap["use_ramdisk"] is False
    assert d_cap["target_dir"] == default_dir
    assert "超过内存盘上限" in d_cap["reason"]

    # Free space too tight for merge headroom (free = 2 GiB, video = 1.5 GiB -> needs ~3.4 GiB)
    monkeypatch.setattr(
        "app.core.storage.shutil.disk_usage",
        lambda p: Usage(5 * gib, 3 * gib, 2 * gib),
    )
    d_space = choose_download_target(
        default_dir=default_dir,
        ramdisk_enabled=True,
        ramdisk_path=str(ram_dir),
        ramdisk_max_video_mb=2048,
        estimated_bytes=int(1.5 * gib),
    )
    assert d_space["use_ramdisk"] is False
    assert d_space["target_dir"] == default_dir
    assert "不足" in d_space["reason"]

    # Size estimation from yt-dlp metadata JSON
    assert _extract_estimated_bytes_from_meta({
        "duration": 100,
        "requested_formats": [
            {"filesize": 100_000_000},
            {"filesize_approx": 10_000_000},
        ],
    }) == 110_000_000
    assert _extract_estimated_bytes_from_meta({
        "duration": 80,
        "requested_formats": [{"tbr": 8000}],  # 8000 kbps * 80s = 80 MB
    }) == 80_000_000
    assert _extract_estimated_bytes_from_meta({"filesize": 55_000_000}) == 55_000_000
    assert _extract_estimated_bytes_from_meta({}) is None


def test_db_retry_dedup_skipped_batch_dedup_and_atomic_delete(tmp_path: Path):
    import pytest

    db = Database(tmp_path / "dedup.db")
    db.init()

    # 1. Skipped video skipped on playlist/channel batch import, allowed on single enqueue
    t_skip = db.enqueue_items([("youtube:sk1", "https://youtu.be/sk1")])["added"][0]
    db.update_task(t_skip["id"], status="skipped")

    batch_res = db.enqueue_items(
        [("youtube:sk1", "https://youtu.be/sk1"), ("youtube:fresh1", "https://youtu.be/fresh1")],
        source_type="playlist",
    )
    assert [t["video_id"] for t in batch_res["added"]] == ["youtube:fresh1"]
    assert batch_res["skipped"] == [
        {"video_id": "youtube:sk1", "url": "https://youtu.be/sk1", "reason": "already_skipped"}
    ]

    single_res = db.enqueue_items([("youtube:sk1", "https://youtu.be/sk1")], source_type="single")
    assert len(single_res["added"]) == 1
    second_id = single_res["added"][0]["id"]

    # 2. retry_task rejects retrying skipped/failed when another task with same video_id is active or done
    with pytest.raises(ValueError, match="已在队列中"):
        db.retry_task(t_skip["id"])

    db.update_task(second_id, status="done", bvid="BV1DUP")
    with pytest.raises(ValueError, match="已成功上传"):
        db.retry_task(t_skip["id"])

    # 3. batch_retry_tasks skips conflicting duplicates and deduplicates within the same batch
    f1 = db.enqueue_items([("youtube:dupFail", "https://youtu.be/dupFail")])["added"][0]["id"]
    db.update_task(f1, status="failed", error="err1")
    f2 = db.enqueue_items([("youtube:dupFail", "https://youtu.be/dupFail")])["added"][0]["id"]
    db.update_task(f2, status="failed", error="err2")

    retried = db.batch_retry_tasks([f1, f2, t_skip["id"]])
    assert [t["id"] for t in retried] == [f1]
    assert db.get_task(f1)["status"] == "pending"
    assert db.get_task(f2)["status"] == "failed"

    # 4. delete_task_if_status only deletes when status matches
    assert db.delete_task_if_status(f1, "downloading") is False
    assert db.get_task(f1) is not None
    assert db.delete_task_if_status(f1, "pending") is True
    assert db.get_task(f1) is None

    # 5. Database.close() checkpoints WAL cleanly
    db.close()


def test_stage_aware_classify_error_and_trust_env_false(tmp_path: Path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from app.core.ai import _get_async_client, close_ai_clients
    from app.core.cookies import test_bilibili_cookie
    from app.core.thumb_cache import ThumbnailProxyCache

    # Stage-aware classify_error
    assert classify_error("权限不足", stage="ai") == "fatal_ai_auth"
    assert classify_error("Error code: 402 - Insufficient Balance", stage="ai") == "fatal_ai_auth"
    assert classify_error("权限不足", stage="download") == "fatal"
    assert classify_error("权限不足", stage="upload") == "fatal_auth"
    assert classify_error("B 站投稿频率过快 code=21016", stage="upload") == "transient"

    # trust_env=False checks
    cdir = tmp_path / "cookies"
    save_bilibili_credential(sessdata="s", bili_jct="j", cookies_dir=cdir)
    seen_client_kwargs: list[dict] = []

    class FakeSyncHttpxClient:
        def __init__(self, **kw):
            seen_client_kwargs.append({"where": "cookies", **kw})

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, *a, **kw):
            return SimpleNamespace(json=lambda: {"code": 0, "data": {"isLogin": True, "uname": "U"}})

    monkeypatch.setattr("httpx.Client", FakeSyncHttpxClient)
    res_bili = test_bilibili_cookie(cdir)
    assert res_bili["ok"] is True
    assert seen_client_kwargs[-1]["trust_env"] is False

    async def _check_async_clients():
        ai_client = _get_async_client("sk-trust-env", "https://api.deepseek.com/v1", "")
        assert ai_client._client._trust_env is False
        await close_ai_clients()

        tc = ThumbnailProxyCache(tmp_path / "tc")
        tc_client = tc._get_client("")
        assert tc_client._trust_env is False
        await tc.close()

    asyncio.run(_check_async_clients())


def test_ytdlp_channel_query_live_guard_audio_track_aria2_and_cover_fallback(tmp_path: Path, monkeypatch):
    import asyncio
    import json
    from app.core.cmd import CommandResult
    from app.core.ytdlp import (
        _DownloadProgressTracker,
        _quality_args,
        _remove_partial_remnants,
        download_video,
        extract_batch_urls,
        extract_meta,
    )

    # 1. Channel query stripping + localized unavailable & live/upcoming entry filtering
    seen_urls: list[str] = []

    async def fake_batch(c, **kw):
        seen_urls.append(c[-1])
        payload = {
            "entries": [
                {"id": "good1234567", "title": "Good VOD", "live_status": "was_live"},
                {"id": "live1234567", "title": "Live Stream", "live_status": "is_live"},
                {"id": "upcm1234567", "title": "Premiere", "live_status": "is_upcoming"},
                {"id": "priv1234567", "title": "[私享视频]"},
                {"id": "memb1234567", "title": "Member Only", "availability": "subscriber_only"},
            ]
        }
        return CommandResult(0, json.dumps(payload).encode(), b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_batch)
    res1 = asyncio.run(extract_batch_urls("https://www.youtube.com/@mkbhd?si=share123"))
    res2 = asyncio.run(extract_batch_urls("https://www.youtube.com/@mkbhd/featured?si=share456"))
    assert seen_urls == [
        "https://www.youtube.com/@mkbhd/videos",
        "https://www.youtube.com/@mkbhd/videos",
    ]
    assert res1 == [("youtube:good1234567", "https://www.youtube.com/watch?v=good1234567")]
    assert res2 == [("youtube:good1234567", "https://www.youtube.com/watch?v=good1234567")]

    # 2. extract_meta blocks live / upcoming / subscriber_only and allows was_live
    meta_payload = {"webpage_url": "https://www.youtube.com/watch?v=v1", "title": "T", "is_live": True}

    async def fake_meta_run(c, **kw):
        return CommandResult(0, json.dumps(meta_payload).encode(), b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_meta_run)
    assert asyncio.run(extract_meta("https://youtu.be/v1"))["ok"] is False

    meta_payload = {"webpage_url": "https://www.youtube.com/watch?v=v1", "title": "T", "live_status": "is_upcoming"}
    assert asyncio.run(extract_meta("https://youtu.be/v1"))["ok"] is False

    meta_payload = {"webpage_url": "https://www.youtube.com/watch?v=v1", "title": "T", "availability": "subscriber_only"}
    assert asyncio.run(extract_meta("https://youtu.be/v1"))["ok"] is False

    meta_payload = {"webpage_url": "https://www.youtube.com/watch?v=v1", "title": "VOD", "live_status": "was_live"}
    ok_vod = asyncio.run(extract_meta("https://youtu.be/v1"))
    assert ok_vod["ok"] is True and ok_vod["title"] == "VOD"

    # 3. _quality_args excludes dubbed tracks and prioritizes lang before acodec:m4a
    q_mp4 = _quality_args("mp4_1080p")
    assert any("dubbed" in x for x in q_mp4)
    s_idx = q_mp4.index("-S")
    assert q_mp4[s_idx + 1].startswith("lang,")

    # 4. aria2c progress parsing + .aria2/.ytdl cleanup
    p_aria = parse_progress_line("[#3a9f12 20MiB/100MiB(20%) CN:8 DL:5.4MiB ETA:14s]")
    assert p_aria is not None
    assert p_aria[0] == 20
    assert "5.4MiB/s" in p_aria[1]
    assert "剩余 14s" in p_aria[1]

    tracker = _DownloadProgressTracker()
    tracker.feed("[download] Destination: ariaVid.f401.mp4")
    t_aria = tracker.feed("[#3a9f12 50MiB/100MiB(50%) CN:8 DL:8.0MiB ETA:6s]")
    assert t_aria is not None and t_aria[0] == 42 and "视频轨" in t_aria[1]

    rem_dir = tmp_path / "rem"
    rem_dir.mkdir()
    (rem_dir / "v1.mp4.aria2").write_bytes(b"a")
    (rem_dir / "v1.mp4.ytdl").write_bytes(b"y")
    (rem_dir / "v1.mp4.part").write_bytes(b"p")
    removed = _remove_partial_remnants("v1", rem_dir)
    assert set(removed) == {"v1.mp4.aria2", "v1.mp4.ytdl", "v1.mp4.part"}

    # 5. ffmpeg cover fallback creates cover when yt-dlp thumbnail missing
    cov_dir = tmp_path / "cov_fb"

    async def fake_dl_with_ffmpeg_fb(cmd, **kw):
        cov_dir.mkdir(parents=True, exist_ok=True)
        if "ffmpeg" in Path(cmd[0]).name.lower() or "-frames:v" in cmd:
            (cov_dir / "fbVid123.jpg").write_bytes(b"ffmpeg-jpg")
            return CommandResult(0, b"", b"")
        (cov_dir / "fbVid123.mp4").write_bytes(b"video-bytes")
        return CommandResult(0, b"", b"")

    monkeypatch.setattr("app.core.ytdlp.run_command", fake_dl_with_ffmpeg_fb)
    monkeypatch.setattr("app.core.ytdlp.check_has_video_track", lambda p: True)
    fb_res = asyncio.run(download_video("https://youtu.be/fbVid123", downloads_dir=cov_dir, cookies_dir=tmp_path / "ck"))
    assert fb_res["ok"] is True
    assert (cov_dir / "fbVid123.jpg").is_file()


def test_pot_manager_orphan_reclaim_and_stderr_tail_logging(tmp_path: Path, monkeypatch, caplog):
    import json
    import logging

    fake_bin = tmp_path / "bgutil-pot.exe"
    fake_bin.write_bytes(b"bin")
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    # Case 1: Orphaned PID from previous crash with stale proxy is terminated and restarted
    (state_dir / "pot_server.json").write_text(
        json.dumps({"pid": 43210, "url": "http://127.0.0.1:4416", "proxy": "http://old:7890"}),
        encoding="utf-8",
    )
    terminated_pids: list[int] = []
    spawned: list[dict] = []

    class FakeProc:
        def __init__(self, cmd, env, stderr_fh):
            self.pid = 55501
            self.cmd = cmd
            self.env = env
            self.stderr_fh = stderr_fh
            self.alive = True
            self.returncode = None

        def poll(self):
            return None if self.alive else 0

        def terminate(self):
            self.alive = False
            self.returncode = 0

        def wait(self, timeout=None):
            self.alive = False
            return 0

    def fake_popen(cmd, **kw):
        p = FakeProc(cmd, kw.get("env", {}), kw.get("stderr"))
        spawned.append({"proc": p, "cmd": cmd, "env": kw.get("env", {})})
        return p

    mgr = PotServerManager(state_dir=state_dir)
    monkeypatch.setattr(mgr, "find_binary", lambda: fake_bin)
    monkeypatch.setattr("app.core.pot._is_pid_running_pot", lambda pid, name="bgutil-pot": pid == 43210)
    monkeypatch.setattr("app.core.pot._terminate_pid", lambda pid: terminated_pids.append(pid))
    monkeypatch.setattr("app.core.pot.subprocess.Popen", fake_popen)
    monkeypatch.setattr("app.core.pot.ping_pot_server", lambda url, timeout=1.5: {"ok": bool(spawned)})

    mgr.start("http://127.0.0.1:4416", proxy="http://new:7891")
    assert terminated_pids == [43210]
    assert len(spawned) == 1
    assert spawned[0]["env"]["HTTP_PROXY"] == "http://new:7891"
    saved_state = json.loads((state_dir / "pot_server.json").read_text(encoding="utf-8"))
    assert saved_state["pid"] == 55501
    mgr.stop()
    assert not (state_dir / "pot_server.json").exists()

    # Case 2: Early process exit logs stderr tail
    def fake_crash_popen(cmd, **kw):
        fh = kw.get("stderr")
        if hasattr(fh, "write"):
            fh.write(b"fatal bind address already in use\n")
            fh.flush()
        p = FakeProc(cmd, kw.get("env", {}), fh)
        p.alive = False
        p.returncode = 1
        return p

    monkeypatch.setattr("app.core.pot._is_pid_running_pot", lambda pid, name="bgutil-pot": False)
    monkeypatch.setattr("app.core.pot.subprocess.Popen", fake_crash_popen)
    monkeypatch.setattr("app.core.pot.ping_pot_server", lambda url, timeout=1.5: {"ok": False})

    with caplog.at_level(logging.WARNING, logger="app.core.pot"):
        mgr.start("http://127.0.0.1:4416", proxy="")
    assert any("fatal bind address already in use" in r.message for r in caplog.records)
    mgr.stop()



