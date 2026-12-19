"""Tests for QueueWorker state machine (review, retry, auth-pause, smart-skip) and FastAPI API."""
from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from app.db import Database
from app.main import create_app
from app.worker import QueueWorker


def _make_media(downloads_dir: Path, video_id: str) -> Path:
    downloads_dir.mkdir(parents=True, exist_ok=True)
    v = downloads_dir / f"{video_id}.mp4"
    c = downloads_dir / f"{video_id}.webp"
    v.write_bytes(b"fake-mp4-data")
    c.write_bytes(b"fake-cover")
    return v


def test_worker_happy_path_with_review_and_cleanup(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "app.db")
    db.init()
    db.update_settings({"require_review": True, "review_timeout_seconds": 10, "auto_cleanup_files": True})
    dl_dir = tmp_path / "downloads"
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")

    task = db.enqueue_items([("youtube:vid1", "https://youtu.be/vid1")])["added"][0]

    async def fake_extract(url, **kw):
        return {"ok": True, "url": url, "title": "Orig", "description": "OrigDesc", "tags": ["t1"], "thumbnail": ""}

    async def fake_ai(**kw):
        return {"ok": True, "title": "AI Title", "description": "AI Desc", "tags": ["标签1", "标签2"], "tid": 171, "tid_reason": "电竞"}

    async def fake_download(url, **kw):
        v = _make_media(dl_dir, "vid1")
        return {"ok": True, "video_path": str(v), "video_id": "vid1", "skipped": False}

    async def fake_upload(**kw):
        assert kw["title"] == "Edited Title"
        assert kw["tid"] == 17
        return {"ok": True, "bvid": "BV1TEST", "aid": "123"}

    monkeypatch.setattr("app.worker.extract_meta", fake_extract)
    monkeypatch.setattr("app.worker.async_rewrite_and_recommend", fake_ai)
    monkeypatch.setattr("app.worker.download_video", fake_download)
    monkeypatch.setattr("app.worker.upload_video", fake_upload)
    monkeypatch.setattr("app.worker.is_valid_video", lambda p: p.is_file())

    async def _run():
        proc = asyncio.create_task(worker.process_one(task))
        # Wait until awaiting_review
        for _ in range(50):
            if db.get_task(task["id"])["status"] == "awaiting_review":
                break
            await asyncio.sleep(0.02)
        assert db.get_task(task["id"])["status"] == "awaiting_review"
        worker.pause_review_countdown(task["id"])
        assert worker.review.is_paused(task["id"]) is True
        worker.submit_review(task["id"], action="approve", title="Edited Title", tid=17)
        await proc

    asyncio.run(_run())

    final = db.get_task(task["id"])
    assert final["status"] == "done"
    assert final["bvid"] == "BV1TEST"
    assert final["reviewed"] is True
    assert worker.cooldown_until is not None
    # Auto cleanup removed downloaded media files
    assert not (dl_dir / "vid1.mp4").exists()
    assert not (dl_dir / "vid1.webp").exists()


def test_worker_fatal_auth_auto_pauses_queue_and_keeps_files(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "app.db")
    db.init()
    db.update_settings({"require_review": False})
    dl_dir = tmp_path / "downloads"
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")

    v = _make_media(dl_dir, "vid2")
    task = db.enqueue_items([("youtube:vid2", "https://youtu.be/vid2")])["added"][0]
    task = db.update_task(
        task["id"],
        original_title="T",
        review_title="T",
        reviewed=True,
        video_path=str(v),
    )

    download_called = False

    async def fake_download(*a, **kw):
        nonlocal download_called
        download_called = True
        return {"ok": True, "video_path": str(v)}

    async def fake_upload(**kw):
        return {"ok": False, "error": "账号未登录 (-101)", "error_kind": "fatal_auth"}

    monkeypatch.setattr("app.worker.download_video", fake_download)
    monkeypatch.setattr("app.worker.upload_video", fake_upload)
    monkeypatch.setattr("app.worker.is_valid_video", lambda p: p.is_file())

    asyncio.run(worker.process_one(task))

    # Smart-skipped download because valid local file + cover already exist!
    assert download_called is False
    final = db.get_task(task["id"])
    assert final["status"] == "failed"
    assert final["error_kind"] == "fatal_auth"
    assert worker.paused is True
    assert "自动暂停" in worker.pause_reason
    # Files kept for retry
    assert v.exists()


def test_worker_transient_error_schedules_backoff_retry(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "app.db")
    db.init()
    db.update_settings({"require_review": False, "max_retries": 3, "base_retry_delay": 10})
    worker = QueueWorker(db, downloads_dir=tmp_path / "downloads", cookies_dir=tmp_path / "cookies")

    task = db.enqueue_items([("youtube:vid3", "https://youtu.be/vid3")])["added"][0]

    async def fake_extract(url, **kw):
        return {"ok": False, "error": "Connection timed out"}

    monkeypatch.setattr("app.worker.extract_meta", fake_extract)
    asyncio.run(worker.process_one(task))

    updated = db.get_task(task["id"])
    assert updated["status"] == "pending"
    assert updated["retry_count"] == 1
    assert updated["next_retry_at"] is not None
    assert worker.paused is False


def test_api_routes_smoke(tmp_path: Path):
    app = create_app(
        db_path=tmp_path / "api.db",
        downloads_dir=tmp_path / "downloads",
        cookies_dir=tmp_path / "cookies",
        start_worker=False,
    )
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        meta = client.get("/api/meta").json()
        assert "deepseek" in meta["providers"]
        assert len(meta["categories"]) > 10
        assert "{title}" in meta["default_rewrite_prompt"]
        assert "{BILIBILI_TID_TABLE}" in meta["default_tid_prompt"]
        assert "{title}" in meta["default_tid_prompt"]

        r1 = client.post("/api/tasks", json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"})
        assert r1.status_code == 200
        assert r1.json()["added_count"] == 1

        # Duplicate skipped
        r2 = client.post("/api/tasks", json={"url": "https://youtu.be/dQw4w9WgXcQ"})
        assert r2.status_code == 200
        assert r2.json()["added_count"] == 0
        assert r2.json()["skipped_count"] == 1

        # Pause & resume
        assert client.post("/api/queue/pause").json()["paused"] is True
        assert client.post("/api/queue/resume").json()["paused"] is False

        # Settings update (including split proxies)
        s = client.put(
            "/api/settings",
            json={
                "upload_interval_minutes": 15,
                "require_review": False,
                "proxy": "http://127.0.0.1:7890",
                "bilibili_proxy": "",
                "ai_proxy": "http://127.0.0.1:7891",
            },
        ).json()
        assert s["upload_interval_minutes"] == 15
        assert s["require_review"] is False
        assert s["proxy"] == "http://127.0.0.1:7890"
        assert s["bilibili_proxy"] == ""
        assert s["ai_proxy"] == "http://127.0.0.1:7891"

        # Retry with re_review=True on a failed task with existing review_title
        task_id = r1.json()["added"][0]["id"]
        app.state.db.update_task(
            task_id,
            status="failed",
            reviewed=True,
            original_title="Orig",
            review_title="AI Title",
            error="标题违规",
        )
        rr = client.post(f"/api/tasks/{task_id}/retry", json={"re_review": True})
        assert rr.status_code == 200
        assert rr.json()["task"]["status"] == "awaiting_review"
        assert rr.json()["task"]["reviewed"] is False

        # Delete task also cleans up local cached files
        v = _make_media(tmp_path / "downloads", "dQw4w9WgXcQ")
        app.state.db.update_task(task_id, video_path=str(v))
        dr = client.delete(f"/api/tasks/{task_id}")
        assert dr.status_code == 200
        assert not v.exists()


def test_worker_persists_runtime_state_and_freezes_review_on_pause(tmp_path: Path):
    db = Database(tmp_path / "state.db")
    db.init()
    db.update_settings({"upload_interval_minutes": 5, "jitter_ratio": 0.0})

    w1 = QueueWorker(db, downloads_dir=tmp_path / "dl", cookies_dir=tmp_path / "ck")
    w1.pause("风控自动暂停")
    w1._start_cooldown(db.get_settings())
    assert w1.paused is True
    assert w1.cooldown_until is not None

    # Simulate process restart -> new worker restores paused & cooldown_until from SQLite
    w2 = QueueWorker(db, downloads_dir=tmp_path / "dl", cookies_dir=tmp_path / "ck")
    assert w2.paused is True
    assert w2.pause_reason == "风控自动暂停"
    assert w2.cooldown_until is not None

    # Verify queue pause freezes review countdown on the real single-track review loop
    task = db.enqueue_items([("youtube:freeze1", "https://youtu.be/freeze1")])["added"][0]
    db.update_task(task["id"], status="awaiting_review", review_title="FreezeMe")
    db.update_settings({"review_timeout_seconds": 2})

    async def _check_freeze():
        w2.review.attach(task["id"], 2)
        loop_task = asyncio.create_task(w2._review_loop())
        try:
            await asyncio.sleep(1.3)
            assert db.get_task(task["id"])["status"] == "awaiting_review"
            assert w2.review.remaining == 2
            assert w2.snapshot_state()["review"]["countdown_paused"] is True
        finally:
            await w2.stop()
            await asyncio.gather(loop_task, return_exceptions=True)

    asyncio.run(_check_freeze())

    w2.resume()
    w2.skip_cooldown()
    w3 = QueueWorker(db, downloads_dir=tmp_path / "dl", cookies_dir=tmp_path / "ck")
    assert w3.paused is False
    assert w3.cooldown_until is None


def test_worker_split_proxies_and_upload_cancel_never_loses_bvid(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "proxy.db")
    db.init()
    db.update_settings({
        "require_review": False,
        "proxy": "http://yt-proxy:7890",
        "bilibili_proxy": "http://bili-proxy:8888",
        "ai_proxy": "http://ai-proxy:9999",
        "auto_cleanup_files": True,
    })
    dl_dir = tmp_path / "downloads"
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")

    task = db.enqueue_items([("youtube:vidp", "https://youtu.be/vidp")])["added"][0]
    seen_proxies: dict[str, str] = {}

    async def fake_extract(url, **kw):
        opts = kw.get("options")
        seen_proxies["extract"] = opts.proxy if opts else kw.get("proxy", "")
        return {"ok": True, "url": url, "title": "Orig", "description": "D", "tags": ["t"], "thumbnail": ""}

    async def fake_ai(**kw):
        opts = kw.get("options")
        seen_proxies["ai"] = opts.proxy if opts else kw.get("proxy", "")
        return {"ok": True, "title": "AI", "description": "D", "tags": ["标签"], "tid": 137, "tid_reason": "明星"}

    async def fake_download(url, **kw):
        opts = kw.get("options")
        seen_proxies["download"] = opts.proxy if opts else kw.get("proxy", "")
        v = _make_media(dl_dir, "vidp")
        return {"ok": True, "video_path": str(v), "video_id": "vidp", "skipped": False}

    async def fake_upload(**kw):
        seen_proxies["upload"] = kw.get("proxy", "")
        # Simulate user clicking cancel right as Bilibili already accepted the video
        worker.cancel_task(task["id"])
        return {"ok": True, "bvid": "BV1RACEWIN", "aid": "777"}

    monkeypatch.setattr("app.worker.extract_meta", fake_extract)
    monkeypatch.setattr("app.worker.async_rewrite_and_recommend", fake_ai)
    monkeypatch.setattr("app.worker.download_video", fake_download)
    monkeypatch.setattr("app.worker.upload_video", fake_upload)
    monkeypatch.setattr("app.worker.is_valid_video", lambda p: p.is_file())

    asyncio.run(worker.process_one(task))

    assert seen_proxies == {
        "extract": "http://yt-proxy:7890",
        "ai": "http://ai-proxy:9999",
        "download": "http://yt-proxy:7890",
        "upload": "http://bili-proxy:8888",
    }
    final = db.get_task(task["id"])
    assert final["status"] == "done"
    assert final["bvid"] == "BV1RACEWIN"
    assert not (dl_dir / "vidp.mp4").exists()


def test_worker_cancel_during_download_cleans_partial_files(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "cancel.db")
    db.init()
    db.update_settings({"require_review": False})
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir(parents=True, exist_ok=True)
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")

    task = db.enqueue_items([("youtube:partvid", "https://youtu.be/partvid")])["added"][0]
    task = db.update_task(task["id"], original_title="Orig", review_title="AI", reviewed=True)

    async def fake_download(url, **kw):
        (dl_dir / "partvid.f401.mp4.part").write_bytes(b"half")
        (dl_dir / "partvid.webp").write_bytes(b"thumb")
        return {"ok": False, "cancelled": True, "error": "任务已取消"}

    monkeypatch.setattr("app.worker.download_video", fake_download)
    asyncio.run(worker.process_one(task))

    final = db.get_task(task["id"])
    assert final["status"] == "failed"
    assert final["error_kind"] == "cancelled"
    assert not (dl_dir / "partvid.f401.mp4.part").exists()
    assert not (dl_dir / "partvid.webp").exists()


def test_worker_youtube_bot_error_auto_pauses_queue(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "yt_auth.db")
    db.init()
    db.update_settings({"require_review": False})
    worker = QueueWorker(db, downloads_dir=tmp_path / "downloads", cookies_dir=tmp_path / "cookies")

    task = db.enqueue_items([("youtube:bot1", "https://youtu.be/bot1")])["added"][0]

    async def fake_extract(url, **kw):
        return {
            "ok": False,
            "error": "ERROR: [youtube] bot1: Sign in to confirm you’re not a bot. Use --cookies-from-browser or --cookies",
        }

    monkeypatch.setattr("app.worker.extract_meta", fake_extract)
    asyncio.run(worker.process_one(task))

    final = db.get_task(task["id"])
    assert final["status"] == "failed"
    assert final["error_kind"] == "fatal_yt_auth"
    assert worker.paused is True
    assert "YouTube" in worker.pause_reason
    assert "自动暂停" in worker.pause_reason


def test_bilibili_qr_login_and_auto_refresh_api(tmp_path: Path, monkeypatch):
    from bilibili_api.login_v2 import QrCodeLoginEvents

    class FakePic:
        content = b"\x89PNG\r\n\x1a\nfake-qr-bytes"

    class FakeCred:
        sessdata = "qr_sess"
        bili_jct = "qr_jct"
        dedeuserid = "88888"
        buvid3 = ""
        buvid4 = ""
        ac_time_value = "qr_refresh_token"

    states = iter([QrCodeLoginEvents.SCAN, QrCodeLoginEvents.CONF, QrCodeLoginEvents.DONE])

    class FakeQrCodeLogin:
        def __init__(self, platform=None):
            self.platform = platform

        async def generate_qrcode(self):
            return None

        def get_qrcode_picture(self):
            return FakePic()

        async def check_state(self):
            return next(states)

        def get_credential(self):
            return FakeCred()

    async def fake_buvid():
        return ("buvid3_auto", "buvid4_auto")

    monkeypatch.setattr("bilibili_api.login_v2.QrCodeLogin", FakeQrCodeLogin)
    monkeypatch.setattr("app.core.bili_auth._fetch_buvid_pair", fake_buvid)
    monkeypatch.setattr(
        "app.core.bili_auth.test_bilibili_cookie",
        lambda cdir, proxy="": {"ok": True, "state": "valid", "uname": "测试UP主"},
    )
    monkeypatch.setattr("app.core.pot.ping_pot_server", lambda *a, **kw: {"ok": True, "version": "0.8.1"})

    app = create_app(
        db_path=tmp_path / "qr.db",
        downloads_dir=tmp_path / "downloads",
        cookies_dir=tmp_path / "cookies",
        start_worker=False,
    )
    with TestClient(app) as client:
        s_resp = client.post("/api/cookies/bilibili/qr/start")
        assert s_resp.status_code == 200
        s_data = s_resp.json()
        assert s_data["ok"] is True
        assert s_data["qr_data_url"].startswith("data:image/png;base64,")
        sid = s_data["session_id"]

        assert client.get(f"/api/cookies/bilibili/qr/poll/{sid}").json()["state"] == "scan"
        assert client.get(f"/api/cookies/bilibili/qr/poll/{sid}").json()["state"] == "confirm"
        done = client.get(f"/api/cookies/bilibili/qr/poll/{sid}").json()
        assert done["ok"] is True and done["state"] == "done"
        assert done["uname"] == "测试UP主"
        assert done["has_refresh_token"] is True

        cookies_info = client.get("/api/cookies").json()
        assert cookies_info["bilibili"]["exists"] is True
        assert cookies_info["bilibili"]["filename"] == "bilibili.json"
        assert cookies_info["bilibili"]["has_refresh_token"] is True

        pot_st = client.get("/api/pot/status").json()
        assert pot_st["running"] is True
        assert pot_st["pot_enabled"] is True
        assert pot_st["youtube_cookie_mode"] == "auto"


def test_bilibili_auto_refresh_updates_saved_credential(tmp_path: Path, monkeypatch):
    from app.core.bili_auth import check_and_refresh_bilibili_cookie
    from app.core.cookies import parse_cookie_pairs, save_bilibili_credential

    cdir = tmp_path / "cookies"
    save_bilibili_credential(
        sessdata="old_sess",
        bili_jct="old_jct",
        dedeuserid="1001",
        buvid3="b3_keep",
        buvid4="b4_keep",
        ac_time_value="old_ac",
        cookies_dir=cdir,
    )

    class FakeRefreshCred:
        def __init__(self, **kw):
            self.sessdata = kw["sessdata"]
            self.bili_jct = kw["bili_jct"]
            self.dedeuserid = kw.get("dedeuserid")
            self.ac_time_value = kw.get("ac_time_value")

        async def check_refresh(self):
            return True

        async def refresh(self):
            self.sessdata = "new_sess"
            self.bili_jct = "new_jct"
            self.ac_time_value = "new_ac"

    monkeypatch.setattr("bilibili_api.utils.network.Credential", FakeRefreshCred)
    monkeypatch.setattr("app.core.bili_auth._configure_bili_network", lambda **kw: None)

    res = asyncio.run(check_and_refresh_bilibili_cookie(cookies_dir=cdir))
    assert res["ok"] is True and res["refreshed"] is True
    pairs = parse_cookie_pairs(cdir / "bilibili.json")
    assert pairs["SESSDATA"] == "new_sess"
    assert pairs["bili_jct"] == "new_jct"
    assert pairs["ac_time_value"] == "new_ac"
    assert pairs["buvid3"] == "b3_keep"


def test_pipeline_strict_predownload_cap_of_one_and_parallel_upload(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "pipe.db")
    db.init()
    db.update_settings({
        "require_review": False,
        "upload_interval_minutes": 10,
        "jitter_ratio": 0.0,
        "auto_cleanup_files": True,
    })
    dl_dir = tmp_path / "downloads"
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")

    added = db.enqueue_items([
        ("youtube:p1", "https://youtu.be/p1"),
        ("youtube:p2", "https://youtu.be/p2"),
        ("youtube:p3", "https://youtu.be/p3"),
    ])["added"]
    id1, id2, id3 = added[0]["id"], added[1]["id"], added[2]["id"]

    downloads_started: list[str] = []
    uploads_started: list[str] = []

    async def fake_extract(url, **kw):
        vid = url.rsplit("/", 1)[-1]
        return {"ok": True, "url": url, "title": f"Orig {vid}", "description": "D", "tags": ["t"], "thumbnail": ""}

    async def fake_ai(**kw):
        return {"ok": True, "title": kw["title"], "description": "D", "tags": ["标签"], "tid": 171, "tid_reason": "电竞"}

    async def fake_download(url, **kw):
        vid = url.rsplit("/", 1)[-1]
        downloads_started.append(vid)
        v = _make_media(dl_dir, vid)
        return {"ok": True, "video_path": str(v), "video_id": vid, "skipped": False}

    upload1_entered = asyncio.Event()
    release_upload1 = asyncio.Event()

    async def fake_upload(**kw):
        vid = kw["source_url"].rsplit("/", 1)[-1]
        uploads_started.append(vid)
        if vid == "p1":
            upload1_entered.set()
            await release_upload1.wait()
        return {"ok": True, "bvid": f"BV_{vid}", "aid": "1"}

    monkeypatch.setattr("app.worker.extract_meta", fake_extract)
    monkeypatch.setattr("app.worker.async_rewrite_and_recommend", fake_ai)
    monkeypatch.setattr("app.worker.download_video", fake_download)
    monkeypatch.setattr("app.worker.upload_video", fake_upload)
    monkeypatch.setattr("app.worker.is_valid_video", lambda p: p.is_file())
    monkeypatch.setattr("app.worker.check_and_refresh_bilibili_cookie", lambda **kw: asyncio.sleep(0))

    async def _run():
        worker.start()
        try:
            # Wait for task 1 to enter upload
            await asyncio.wait_for(upload1_entered.wait(), timeout=5.0)

            # While task 1 is uploading, task 2 should pre-download into ready_to_upload
            for _ in range(100):
                if db.get_task(id2)["status"] == "ready_to_upload":
                    break
                await asyncio.sleep(0.02)
            assert db.get_task(id2)["status"] == "ready_to_upload"

            # Give download loop extra ticks and verify strict cap=1: p3 must NOT download yet!
            await asyncio.sleep(0.15)
            assert downloads_started == ["p1", "p2"]
            assert db.get_task(id3)["status"] in ("pending", "ready_to_download")

            # Finish task 1 -> enters cooldown; p2 stays ready_to_upload, p3 STILL must not download
            release_upload1.set()
            for _ in range(100):
                if db.get_task(id1)["status"] == "done":
                    break
                await asyncio.sleep(0.02)
            assert db.get_task(id1)["status"] == "done"
            assert worker.cooldown_until is not None
            await asyncio.sleep(0.1)
            assert downloads_started == ["p1", "p2"]

            # Skip cooldown -> p2 uploads -> slot frees -> p3 pre-downloads immediately!
            worker.skip_cooldown()
            for _ in range(150):
                if db.get_task(id2)["status"] == "done" and db.get_task(id3)["status"] == "ready_to_upload":
                    break
                await asyncio.sleep(0.02)
            assert db.get_task(id2)["status"] == "done"
            assert db.get_task(id3)["status"] == "ready_to_upload"
            assert downloads_started == ["p1", "p2", "p3"]
            assert uploads_started == ["p1", "p2"]
        finally:
            await worker.stop()
            db.close()

    asyncio.run(_run())


def test_pipeline_batch_preprocess_buffer_and_cancel_in_flight_ai(tmp_path: Path, monkeypatch):
    from app.config import PREPROCESS_REVIEW_BUFFER

    db = Database(tmp_path / "buf.db")
    db.init()
    db.update_settings({"require_review": True, "review_timeout_seconds": 0})
    worker = QueueWorker(db, downloads_dir=tmp_path / "dl", cookies_dir=tmp_path / "ck")

    items = [(f"youtube:b{i}", f"https://youtu.be/b{i}") for i in range(PREPROCESS_REVIEW_BUFFER + 2)]
    db.enqueue_items(items)

    async def fake_extract(url, **kw):
        return {"ok": True, "url": url, "title": f"T {url[-2:]}", "description": "", "tags": [], "thumbnail": ""}

    async def fake_ai(**kw):
        return {"ok": True, "title": kw["title"], "description": "", "tags": ["标签"], "tid": 171, "tid_reason": ""}

    monkeypatch.setattr("app.worker.extract_meta", fake_extract)
    monkeypatch.setattr("app.worker.async_rewrite_and_recommend", fake_ai)
    monkeypatch.setattr("app.worker.check_and_refresh_bilibili_cookie", lambda **kw: asyncio.sleep(0))

    async def _run():
        worker.start()
        try:
            for _ in range(150):
                if db.count_by_statuses(("awaiting_review",)) == PREPROCESS_REVIEW_BUFFER:
                    break
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.1)
            # Bounded buffer: exactly PREPROCESS_REVIEW_BUFFER awaiting review, remainder still pending
            assert db.count_by_statuses(("awaiting_review",)) == PREPROCESS_REVIEW_BUFFER
            assert db.count_by_statuses(("pending",)) == 2
        finally:
            await worker.stop()

        # Verify cancelling an in-flight AsyncOpenAI rewrite aborts immediately (on active worker)
        worker._stop_event.clear()
        slow_task = db.enqueue_items([("youtube:slow1", "https://youtu.be/slow1")])["added"][0]
        ai_entered = asyncio.Event()

        async def slow_ai(**kw):
            ai_entered.set()
            await asyncio.sleep(30.0)
            return {"ok": True, "title": "Never", "description": "", "tags": [], "tid": 171}

        monkeypatch.setattr("app.worker.async_rewrite_and_recommend", slow_ai)
        proc = asyncio.create_task(worker._run_preprocess_one(slow_task, db.get_settings()))
        await asyncio.wait_for(ai_entered.wait(), timeout=2.0)
        worker.cancel_task(slow_task["id"])
        await asyncio.wait_for(proc, timeout=2.0)
        final = db.get_task(slow_task["id"])
        assert final["status"] == "failed"
        assert final["error_kind"] == "cancelled"
        db.close()

    asyncio.run(_run())


def test_worker_graceful_stop_preserves_running_status_for_restart_recovery(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "shutdown.db")
    db.init()
    db.update_settings({"require_review": False})
    dl_dir = tmp_path / "downloads"
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")

    task = db.enqueue_items([("youtube:stop1", "https://youtu.be/stop1")])["added"][0]
    db.update_task(task["id"], status="ready_to_download", reviewed=True, original_title="T", review_title="T")

    dl_started = asyncio.Event()

    async def slow_download(url, **kw):
        dl_started.set()
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            raise
        return {"ok": False, "cancelled": True, "error": "cancelled"}

    monkeypatch.setattr("app.worker.download_video", slow_download)
    monkeypatch.setattr("app.worker.check_and_refresh_bilibili_cookie", lambda **kw: asyncio.sleep(0))

    async def _run():
        worker.start()
        await asyncio.wait_for(dl_started.wait(), timeout=2.0)
        assert db.get_task(task["id"])["status"] == "downloading"
        await worker.stop()

    asyncio.run(_run())

    # Graceful shutdown must NOT mark active task as manually cancelled/failed
    after_stop = db.get_task(task["id"])
    assert after_stop["status"] == "downloading"
    assert after_stop["error_kind"] == ""

    # Next startup self-healing cleanly restores it to ready_to_download
    recovered = db.reset_interrupted_tasks()
    assert recovered == 1
    assert db.get_task(task["id"])["status"] == "ready_to_download"
    db.close()


def test_api_security_guards_and_state_conflicts(tmp_path: Path):
    app = create_app(
        db_path=tmp_path / "sec.db",
        downloads_dir=tmp_path / "downloads",
        cookies_dir=tmp_path / "cookies",
        start_worker=False,
    )
    with TestClient(app) as client:
        # 1. DNS rebinding host rejection
        bad_host = client.get("/api/settings", headers={"Host": "evil.example.com:8010"})
        assert bad_host.status_code == 403

        # 2. Cross-site CSRF rejection on mutating endpoints
        bad_origin = client.post("/api/queue/pause", headers={"Origin": "https://evil.example.com"})
        assert bad_origin.status_code == 403
        bad_sfs = client.post("/api/queue/pause", headers={"Sec-Fetch-Site": "cross-site"})
        assert bad_sfs.status_code == 403

        # 3. API key is never returned in plaintext; blank PUT preserves stored key
        put_key = client.put("/api/settings", json={"api_key": "sk-secret-1234567890"}).json()
        assert put_key["api_key"] == ""
        assert put_key["api_key_configured"] is True
        assert "1234567890" not in put_key["api_key_masked"]
        assert app.state.db.get_settings()["api_key"] == "sk-secret-1234567890"

        put_other = client.put("/api/settings", json={"api_key": "", "max_retries": 5}).json()
        assert put_other["max_retries"] == 5
        assert put_other["api_key_configured"] is True
        assert app.state.db.get_settings()["api_key"] == "sk-secret-1234567890"

        # 4. Non-HTTP URL / flag-injection payload rejected at API boundary
        bad_url = client.post("/api/tasks", json={"url": "--exec calc.exe"})
        assert bad_url.status_code == 422

        # 5. Oversized cookie upload rejected with 413
        big_cookie = client.post(
            "/api/cookies/upload",
            data={"kind": "youtube"},
            files={"file": ("big.txt", b"a" * (2 * 1024 * 1024 + 10), "text/plain")},
        )
        assert big_cookie.status_code == 413

        # 6. Review / retry / regenerate-ai state conflict protection
        created = client.post("/api/tasks", json={"url": "https://youtu.be/secVid1"}).json()["added"][0]
        tid = created["id"]
        app.state.db.update_task(tid, status="done", bvid="BV1DONE", review_title="KeepMe")

        rev_conflict = client.post(
            f"/api/tasks/{tid}/review",
            json={"action": "approve", "title": "OverwriteAttempt"},
        )
        assert rev_conflict.status_code == 409
        assert app.state.db.get_task(tid)["review_title"] == "KeepMe"

        retry_conflict = client.post(f"/api/tasks/{tid}/retry", json={"re_review": False})
        assert retry_conflict.status_code == 409

        regen_conflict = client.post(f"/api/tasks/{tid}/regenerate-ai")
        assert regen_conflict.status_code == 400


def test_new_frontend_support_endpoints(tmp_path: Path, monkeypatch):
    import logging

    app = create_app(
        db_path=tmp_path / "fe_api.db",
        downloads_dir=tmp_path / "downloads",
        cookies_dir=tmp_path / "cookies",
        start_worker=False,
    )

    captured_opts = {}

    async def fake_test_ai(opts):
        captured_opts["provider"] = opts.provider
        captured_opts["api_key"] = opts.api_key
        captured_opts["model_name"] = opts.model_name
        return {"ok": True, "model": opts.model_name, "latency_ms": 42, "message": "连接成功"}

    monkeypatch.setattr("app.main.async_test_ai_connection", fake_test_ai)

    with TestClient(app) as client:
        # 1. Static built assets mount check
        index_html = client.get("/")
        assert index_html.status_code == 200
        assert 'id="root"' in index_html.text

        # 2. Test AI uses saved key when draft key is omitted
        client.put("/api/settings", json={"api_key": "sk-saved-key", "model_name": "deepseek-chat"})
        res_ai = client.post("/api/settings/test-ai", json={"provider": "deepseek", "model_name": "deepseek-reasoner"})
        assert res_ai.status_code == 200
        assert res_ai.json()["ok"] is True
        assert captured_opts["api_key"] == "sk-saved-key"
        assert captured_opts["model_name"] == "deepseek-reasoner"

        # 3. Proxy image SSRF protection: non-YouTube host rejected
        bad_img = client.get("/api/proxy-image", params={"url": "http://127.0.0.1:8010/api/settings"})
        assert bad_img.status_code == 400
        bad_img2 = client.get("/api/proxy-image", params={"url": "https://evil.example.com/a.jpg"})
        assert bad_img2.status_code == 400

        # 4. Ring log buffer captures app logger entries
        logging.getLogger("app.test_probe").info("frontend-log-probe-123")
        logs_res = client.get("/api/logs")
        assert logs_res.status_code == 200
        msgs = [item["message"] for item in logs_res.json()["items"]]
        assert any("frontend-log-probe-123" in m for m in msgs)

        # 5. History keyword search (q param)
        t1 = client.post("/api/tasks", json={"url": "https://youtu.be/histVidA"}).json()["added"][0]["id"]
        t2 = client.post("/api/tasks", json={"url": "https://youtu.be/histVidB"}).json()["added"][0]["id"]
        app.state.db.update_task(t1, status="done", review_title="英雄联盟世界赛集锦", bvid="BV1LOL999")
        app.state.db.update_task(t2, status="failed", review_title="Python 异步编程教程", error="网络超时")

        q_title = client.get("/api/history", params={"q": "世界赛"}).json()["items"]
        assert len(q_title) == 1 and q_title[0]["bvid"] == "BV1LOL999"

        q_bvid = client.get("/api/history", params={"q": "BV1LOL"}).json()["items"]
        assert len(q_bvid) == 1 and q_bvid[0]["id"] == t1

        q_err = client.get("/api/history", params={"q": "网络超时"}).json()["items"]
        assert len(q_err) == 1 and q_err[0]["id"] == t2

        # 6. History pagination & real total count
        t3 = client.post("/api/tasks", json={"url": "https://youtu.be/histVidC"}).json()["added"][0]["id"]
        app.state.db.update_task(t3, status="skipped", review_title="跳过测试视频")

        page1 = client.get("/api/history", params={"page": 1, "page_size": 2}).json()
        assert page1["total"] == 3
        assert page1["page"] == 1
        assert page1["page_size"] == 2
        assert page1["total_pages"] == 2
        assert len(page1["items"]) == 2

        page2 = client.get("/api/history", params={"page": 2, "page_size": 2}).json()
        assert page2["total"] == 3
        assert page2["page"] == 2
        assert page2["total_pages"] == 2
        assert len(page2["items"]) == 1
        assert page2["items"][0]["id"] not in {i["id"] for i in page1["items"]}

        # Out-of-range page clamps back to last valid page
        page_oob = client.get("/api/history", params={"page": 99, "page_size": 2}).json()
        assert page_oob["page"] == 2
        assert page_oob["total"] == 3
        assert len(page_oob["items"]) == 1

        # Filtered total count
        done_page = client.get("/api/history", params={"status": "done", "page": 1, "page_size": 10}).json()
        assert done_page["total"] == 1
        assert done_page["total_pages"] == 1
        assert done_page["items"][0]["id"] == t1


def test_auto_predownload_disabled_waits_for_upload_and_cooldown_while_manual_bypasses(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "autopre.db")
    db.init()
    db.update_settings({
        "require_review": False,
        "auto_predownload": False,
        "upload_interval_minutes": 10,
        "jitter_ratio": 0.0,
        "auto_cleanup_files": True,
    })
    dl_dir = tmp_path / "downloads"
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")

    added = db.enqueue_items([
        ("youtube:a1", "https://youtu.be/a1"),
        ("youtube:a2", "https://youtu.be/a2"),
        ("youtube:a3", "https://youtu.be/a3"),
    ])["added"]
    id1, id2, id3 = added[0]["id"], added[1]["id"], added[2]["id"]
    # Mark all 3 reviewed & ready_to_download so we isolate download/upload stage behavior
    for tid, vid in ((id1, "a1"), (id2, "a2"), (id3, "a3")):
        db.update_task(tid, status="ready_to_download", reviewed=True, original_title=vid, review_title=vid)

    downloads_started: list[str] = []
    upload1_entered = asyncio.Event()
    release_upload1 = asyncio.Event()

    async def fake_download(url, **kw):
        vid = url.rsplit("/", 1)[-1]
        downloads_started.append(vid)
        v = _make_media(dl_dir, vid)
        return {"ok": True, "video_path": str(v), "video_id": vid, "skipped": False}

    async def fake_upload(**kw):
        vid = kw["source_url"].rsplit("/", 1)[-1]
        if vid == "a1":
            upload1_entered.set()
            await release_upload1.wait()
        return {"ok": True, "bvid": f"BV_{vid}", "aid": "1"}

    monkeypatch.setattr("app.worker.download_video", fake_download)
    monkeypatch.setattr("app.worker.upload_video", fake_upload)
    monkeypatch.setattr("app.worker.is_valid_video", lambda p: p.is_file())
    monkeypatch.setattr("app.worker.check_and_refresh_bilibili_cookie", lambda **kw: asyncio.sleep(0))

    async def _run():
        worker.start()
        try:
            # 1. With upload idle and no cooldown, a1 downloads just-in-time and starts uploading
            await asyncio.wait_for(upload1_entered.wait(), timeout=5.0)
            await asyncio.sleep(0.15)
            # auto_predownload=False -> a2 must NOT pre-download while a1 is uploading
            assert downloads_started == ["a1"]
            assert db.get_task(id2)["status"] == "ready_to_download"

            # 2. Finish a1 -> enters cooldown; a2 STILL must not auto pre-download during cooldown
            release_upload1.set()
            for _ in range(100):
                if db.get_task(id1)["status"] == "done":
                    break
                await asyncio.sleep(0.02)
            assert db.get_task(id1)["status"] == "done"
            assert worker.cooldown_until is not None
            await asyncio.sleep(0.15)
            assert downloads_started == ["a1"]
            assert db.get_task(id2)["status"] == "ready_to_download"

            # 3. Manual pre-download on a2 AND a3 bypasses both auto_predownload=False AND buffer cap=1!
            worker.request_predownload(id2)
            worker.request_predownload(id3)
            for _ in range(150):
                if (
                    db.get_task(id2)["status"] == "ready_to_upload"
                    and db.get_task(id3)["status"] == "ready_to_upload"
                ):
                    break
                await asyncio.sleep(0.02)
            assert db.get_task(id2)["status"] == "ready_to_upload"
            assert db.get_task(id3)["status"] == "ready_to_upload"
            assert downloads_started == ["a1", "a2", "a3"]
        finally:
            await worker.stop()
            db.close()

    asyncio.run(_run())


def test_manual_predownload_on_pending_task_preserves_review_and_smart_skips_later(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "pendpre.db")
    db.init()
    db.update_settings({"require_review": True, "review_timeout_seconds": 0, "auto_predownload": False})
    dl_dir = tmp_path / "downloads"
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")

    task = db.enqueue_items([("youtube:pend1", "https://youtu.be/pend1")])["added"][0]
    tid = task["id"]
    download_calls = 0

    async def fake_download(url, **kw):
        nonlocal download_calls
        download_calls += 1
        v = _make_media(dl_dir, "pend1")
        return {"ok": True, "video_path": str(v), "video_id": "pend1", "skipped": False}

    monkeypatch.setattr("app.worker.download_video", fake_download)
    monkeypatch.setattr("app.worker.is_valid_video", lambda p: p.is_file())

    async def _run():
        res = worker.request_predownload(tid)
        assert res["ok"] is True and res["queued"] is True
        assert tid in worker.snapshot_state()["predownload_queue"]

        # Run a single download step -> downloads video and returns task to pending with video_path set
        await worker._download_step()
        after_dl = db.get_task(tid)
        assert after_dl["status"] == "pending"
        assert after_dl["reviewed"] is False
        assert after_dl["video_path"].endswith("pend1.mp4")
        assert download_calls == 1
        assert tid not in worker.snapshot_state()["predownload_queue"]

        # Requesting predownload again on already-downloaded pending task reports already_downloaded
        res2 = worker.request_predownload(tid)
        assert res2["already_downloaded"] is True
        assert res2["queued"] is False

        # Once reviewed & ready_to_download, Stage 3 smart-skips download and promotes to ready_to_upload
        db.update_task(tid, status="ready_to_download", reviewed=True, original_title="T", review_title="T")
        await worker._download_step()
        after_review_dl = db.get_task(tid)
        assert after_review_dl["status"] == "ready_to_upload"
        assert download_calls == 1  # No duplicate download!
        db.close()

    asyncio.run(_run())


def test_predownload_api_endpoints_and_clear_pending_cleanup(tmp_path: Path):
    app = create_app(
        db_path=tmp_path / "pre_api.db",
        downloads_dir=tmp_path / "downloads",
        cookies_dir=tmp_path / "cookies",
        start_worker=False,
    )
    with TestClient(app) as client:
        # 1. auto_predownload defaults to True and can be toggled via PUT /api/settings
        s0 = client.get("/api/settings").json()
        assert s0["auto_predownload"] is True
        s1 = client.put("/api/settings", json={"auto_predownload": False}).json()
        assert s1["auto_predownload"] is False

        # 2. Enqueue task, manually queue predownload, then cancel predownload queue
        created = client.post("/api/tasks", json={"url": "https://youtu.be/preApi01"}).json()["added"][0]
        tid = created["id"]

        r_add = client.post(f"/api/tasks/{tid}/predownload")
        assert r_add.status_code == 200
        body = r_add.json()
        assert body["ok"] is True and body["queued"] is True
        assert tid in body["worker"]["predownload_queue"]

        r_del = client.delete(f"/api/tasks/{tid}/predownload")
        assert r_del.status_code == 200
        assert r_del.json()["removed"] is True
        assert tid not in r_del.json()["worker"]["predownload_queue"]

        # 3. 404 for unknown task, 409 for non-waiting status
        assert client.post("/api/tasks/999999/predownload").status_code == 404
        app.state.db.update_task(tid, status="done", bvid="BV1PRE")
        assert client.post(f"/api/tasks/{tid}/predownload").status_code == 409

        # 4. clear_pending cleans up locally pre-downloaded files of pending tasks
        created2 = client.post("/api/tasks", json={"url": "https://youtu.be/preApi02"}).json()["added"][0]
        tid2 = created2["id"]
        v = _make_media(tmp_path / "downloads", "preApi02")
        app.state.db.update_task(tid2, video_path=str(v))
        clr = client.delete("/api/queue/pending")
        assert clr.status_code == 200
        assert clr.json()["removed"] == 1
        assert not v.exists()


def test_thumb_proxy_cache_downgrade_disk_hit_and_history_counts(tmp_path: Path, monkeypatch):
    from app.core.thumb_cache import ThumbnailProxyCache, build_candidate_urls

    # 1. Candidate URL downgrade prefers lightweight mqdefault for thumb size
    raw_webp = "https://i.ytimg.com/vi_webp/aRAZCwxXPpM/maxresdefault.webp"
    thumb_cands = build_candidate_urls(raw_webp, size="thumb")
    assert thumb_cands[0] == "https://i.ytimg.com/vi_webp/aRAZCwxXPpM/mqdefault.webp"
    assert thumb_cands[-1] == raw_webp
    assert build_candidate_urls(raw_webp, size="full") == [raw_webp]

    # 2. Proxy image caches to memory & disk and serves subsequent calls with zero upstream fetches
    calls: list[str] = []

    async def fake_fetch(self, candidates, proxy):
        calls.append(candidates[0])
        return b"\xff\xd8\xff\xe0fake-jpeg-bytes", "image/jpeg"

    monkeypatch.setattr(ThumbnailProxyCache, "_fetch_with_fallback", fake_fetch)

    app = create_app(
        db_path=tmp_path / "perf.db",
        downloads_dir=tmp_path / "downloads",
        cookies_dir=tmp_path / "cookies",
        start_worker=False,
    )
    with TestClient(app) as client:
        r1 = client.get("/api/proxy-image", params={"url": raw_webp})
        assert r1.status_code == 200
        assert r1.content == b"\xff\xd8\xff\xe0fake-jpeg-bytes"
        assert "immutable" in r1.headers.get("cache-control", "")
        assert len(calls) == 1

        # Second request hits memory cache
        r2 = client.get("/api/proxy-image", params={"url": raw_webp})
        assert r2.status_code == 200
        assert len(calls) == 1

        # Clear memory cache -> third request hits disk cache without upstream fetch
        app.state.thumb_cache._mem.clear()
        app.state.thumb_cache._mem_bytes = 0
        r3 = client.get("/api/proxy-image", params={"url": raw_webp})
        assert r3.status_code == 200
        assert len(calls) == 1

        # 3. /api/history/counts and inline counts in /api/history
        t1 = client.post("/api/tasks", json={"url": "https://youtu.be/cntVid1"}).json()["added"][0]["id"]
        t2 = client.post("/api/tasks", json={"url": "https://youtu.be/cntVid2"}).json()["added"][0]["id"]
        t3 = client.post("/api/tasks", json={"url": "https://youtu.be/cntVid3"}).json()["added"][0]["id"]
        app.state.db.update_task(t1, status="done", bvid="BV1CNT1")
        app.state.db.update_task(t2, status="failed", error="err")
        app.state.db.update_task(t3, status="skipped")

        counts = client.get("/api/history/counts").json()
        assert counts == {"all": 3, "done": 1, "failed": 1, "skipped": 1}

        hist = client.get("/api/history", params={"status": "done", "page": 1, "page_size": 10}).json()
        assert hist["total"] == 1
        assert hist["counts"] == {"all": 3, "done": 1, "failed": 1, "skipped": 1}


def test_event_bus_cross_thread_publish_and_progress_throttle(tmp_path: Path):
    import threading
    from app.core.utils import EventBus

    # 1. Cross-thread EventBus.publish wakes event loop immediately
    async def _check_bus():
        bus = EventBus(maxsize=8)
        q = bus.subscribe()

        def _bg():
            bus.publish("state", {"paused": True})

        t = threading.Thread(target=_bg)
        t.start()
        msg = await asyncio.wait_for(q.get(), timeout=1.0)
        t.join(timeout=1.0)
        assert msg == {"event": "state", "data": {"paused": True}}

    asyncio.run(_check_bus())

    # 2. Worker progress publishing is throttled for rapid mid-download ticks
    db = Database(tmp_path / "throttle.db")
    db.init()
    worker = QueueWorker(db, downloads_dir=tmp_path / "dl", cookies_dir=tmp_path / "ck")

    async def _check_throttle():
        q = worker.subscribe()
        for pct in range(1, 30):
            worker._set_progress(1, "downloading", pct, f"正在下载 {pct}%")
        published = 0
        while not q.empty():
            q.get_nowait()
            published += 1
        # Rapid burst should be throttled down dramatically (only initial boundary emitted)
        assert published == 1
        # Boundary 99% always emits immediately
        worker._set_progress(1, "downloading", 99, "正在合并...")
        assert not q.empty()
        db.close()

    asyncio.run(_check_throttle())


def test_compact_state_detail_batch_endpoints_gzip_and_fts5_search(tmp_path: Path):
    app = create_app(
        db_path=tmp_path / "opt2.db",
        downloads_dir=tmp_path / "downloads",
        cookies_dir=tmp_path / "cookies",
        start_worker=False,
    )
    assert app.state.db._fts5_enabled is True

    with TestClient(app) as client:
        # 1. GZip compression on large JSON endpoints & Cache-Control on /api/meta
        meta_resp = client.get("/api/meta", headers={"Accept-Encoding": "gzip"})
        assert meta_resp.status_code == 200
        assert meta_resp.headers.get("content-encoding") == "gzip"
        assert "max-age=3600" in meta_resp.headers.get("cache-control", "")

        # 2. Batch enqueue single URLs in one call
        batch_res = client.post(
            "/api/tasks/batch",
            json={
                "urls": [
                    "https://youtu.be/batchV1",
                    "https://youtu.be/batchV2",
                    "https://youtu.be/batchV1",  # duplicate
                    "not-a-valid-url",
                ],
                "limit": 0,
            },
        )
        assert batch_res.status_code == 200
        bdata = batch_res.json()
        assert bdata["added_count"] == 2
        assert bdata["skipped_count"] == 1
        assert len(bdata["failed"]) == 1

        queue = client.get("/api/state").json()["queue"]
        id1, id2 = queue[0]["id"], queue[1]["id"]
        long_desc = "长视频简介内容" * 200
        app.state.db.update_task(id1, original_description=long_desc, review_description=long_desc)

        # 3. Compact state trims pending descriptions while /api/tasks/{id} returns full payload
        compact_queue = client.get("/api/state", params={"compact": 1}).json()["queue"]
        t1_compact = next(t for t in compact_queue if t["id"] == id1)
        assert t1_compact["original_description"] == ""
        assert t1_compact["details_loaded"] is False

        t1_full = client.get(f"/api/tasks/{id1}").json()
        assert t1_full["original_description"] == long_desc

        # 4. Batch review approves multiple awaiting_review tasks in one request
        app.state.db.update_task(id1, status="awaiting_review", review_title="审核标题1")
        app.state.db.update_task(id2, status="awaiting_review", review_title="审核标题2")
        rev_res = client.post(
            "/api/tasks/batch-review",
            json={
                "items": [
                    {"task_id": id1, "action": "approve", "title": "终稿1", "tid": 171},
                    {"task_id": id2, "action": "approve", "title": "终稿2", "tid": 17},
                ]
            },
        )
        assert rev_res.status_code == 200
        assert rev_res.json()["processed_count"] == 2
        assert app.state.db.get_task(id1)["status"] == "ready_to_download"
        assert app.state.db.get_task(id2)["review_title"] == "终稿2"

        # 5. Batch retry resets multiple failed tasks in a single transaction
        app.state.db.update_task(id1, status="failed", error="超时错误ABC")
        app.state.db.update_task(id2, status="skipped", review_title="跳过测试XYZ")
        retry_res = client.post("/api/tasks/batch-retry", json={"task_ids": [id1, id2], "re_review": False})
        assert retry_res.status_code == 200
        assert retry_res.json()["retried_count"] == 2
        assert app.state.db.get_task(id1)["status"] == "ready_to_download"
        assert app.state.db.get_task(id2)["status"] == "ready_to_download"

        # 6. FTS5 trigram search works after updates (both >=3 chars via FTS5 and <3 chars fallback)
        app.state.db.update_task(id1, status="done", review_title="黑神话悟空BOSS无伤速通", bvid="BV1WUKONG")
        app.state.db.update_task(id2, status="failed", review_title="Rust 异步运行时源码解析", error="代理连接重置")

        assert len(client.get("/api/history", params={"q": "无伤速通"}).json()["items"]) == 1
        assert len(client.get("/api/history", params={"q": "BV1WUKONG"}).json()["items"]) == 1
        assert len(client.get("/api/history", params={"q": "悟空"}).json()["items"]) == 1  # 2-char fallback
        assert len(client.get("/api/history", params={"q": "连接重置"}).json()["items"]) == 1


def test_worker_ramdisk_priority_oversize_and_runtime_fallback(tmp_path: Path, monkeypatch):
    from collections import namedtuple

    Usage = namedtuple("Usage", ["total", "used", "free"])
    gib = 1024 ** 3
    monkeypatch.setattr(
        "app.core.storage.shutil.disk_usage",
        lambda p: Usage(6 * gib, 0, 6 * gib),
    )

    db = Database(tmp_path / "ram_worker.db")
    db.init()
    dl_dir = tmp_path / "downloads"
    ram_dir = tmp_path / "ramdisk"
    db.update_settings({
        "require_review": False,
        "auto_cleanup_files": True,
        "ramdisk_enabled": True,
        "ramdisk_path": str(ram_dir),
        "ramdisk_max_video_mb": 2048,
    })
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")

    monkeypatch.setattr("app.worker.is_valid_video", lambda p: p.is_file())

    # --- Case 1: Normal video fits in RAM disk -> downloaded to ram_dir & cleaned up from ram_dir ---
    t1 = db.enqueue_items([("youtube:ramOk1", "https://youtu.be/ramOk1")])["added"][0]
    t1 = db.update_task(t1["id"], status="ready_to_download", reviewed=True, review_title="T1")
    recorded_dirs: list[Path] = []

    async def fake_est_small(url, **kw):
        return 500 * 1024 * 1024  # 500 MB

    async def fake_dl_ok(url, *, downloads_dir, **kw):
        recorded_dirs.append(Path(downloads_dir))
        v = _make_media(Path(downloads_dir), "ramOk1")
        return {"ok": True, "video_path": str(v), "video_id": "ramOk1", "skipped": False}

    async def fake_up_ok(**kw):
        assert Path(kw["video_path"]).parent == ram_dir
        return {"ok": True, "bvid": "BV1RAM1", "aid": "1"}

    monkeypatch.setattr("app.worker.estimate_download_size", fake_est_small)
    monkeypatch.setattr("app.worker.download_video", fake_dl_ok)
    monkeypatch.setattr("app.worker.upload_video", fake_up_ok)

    asyncio.run(worker.process_one(t1))
    assert recorded_dirs == [ram_dir]
    assert db.get_task(t1["id"])["status"] == "done"
    # Auto cleanup deleted files from RAM disk!
    assert not (ram_dir / "ramOk1.mp4").exists()
    assert not (ram_dir / "ramOk1.webp").exists()

    # --- Case 2: Oversize video (> 2048 MB) -> automatically falls back to local disk ---
    t2 = db.enqueue_items([("youtube:ramBig2", "https://youtu.be/ramBig2")])["added"][0]
    t2 = db.update_task(t2["id"], status="ready_to_download", reviewed=True, review_title="T2")
    recorded_dirs.clear()

    async def fake_est_big(url, **kw):
        return 3 * gib

    async def fake_dl_big(url, *, downloads_dir, **kw):
        recorded_dirs.append(Path(downloads_dir))
        v = _make_media(Path(downloads_dir), "ramBig2")
        return {"ok": True, "video_path": str(v), "video_id": "ramBig2", "skipped": False}

    async def fake_up_big(**kw):
        assert Path(kw["video_path"]).parent == dl_dir
        return {"ok": True, "bvid": "BV1BIG2", "aid": "2"}

    monkeypatch.setattr("app.worker.estimate_download_size", fake_est_big)
    monkeypatch.setattr("app.worker.download_video", fake_dl_big)
    monkeypatch.setattr("app.worker.upload_video", fake_up_big)

    asyncio.run(worker.process_one(t2))
    assert recorded_dirs == [dl_dir]
    assert db.get_task(t2["id"])["status"] == "done"
    assert not (dl_dir / "ramBig2.mp4").exists()

    # --- Case 3: Runtime disk-full inside RAM disk -> cleans partial & retries on local disk ---
    t3 = db.enqueue_items([("youtube:ramFull3", "https://youtu.be/ramFull3")])["added"][0]
    t3 = db.update_task(t3["id"], status="ready_to_download", reviewed=True, review_title="T3")
    recorded_dirs.clear()

    async def fake_est_unknown(url, **kw):
        return None

    async def fake_dl_enospc_then_ok(url, *, downloads_dir, **kw):
        d = Path(downloads_dir)
        recorded_dirs.append(d)
        if d == ram_dir:
            d.mkdir(parents=True, exist_ok=True)
            (d / "ramFull3.f313.webm.part").write_bytes(b"partial")
            return {"ok": False, "error": "ERROR: [Errno 28] No space left on device"}
        v = _make_media(d, "ramFull3")
        return {"ok": True, "video_path": str(v), "video_id": "ramFull3", "skipped": False}

    async def fake_up_3(**kw):
        assert Path(kw["video_path"]).parent == dl_dir
        return {"ok": True, "bvid": "BV1FULL3", "aid": "3"}

    monkeypatch.setattr("app.worker.estimate_download_size", fake_est_unknown)
    monkeypatch.setattr("app.worker.download_video", fake_dl_enospc_then_ok)
    monkeypatch.setattr("app.worker.upload_video", fake_up_3)

    asyncio.run(worker.process_one(t3))
    assert recorded_dirs == [ram_dir, dl_dir]
    assert not (ram_dir / "ramFull3.f313.webm.part").exists()
    assert db.get_task(t3["id"])["status"] == "done"

    # --- Case 4: Anti-crowding in _download_step when ramdisk_enabled=True ---
    t4 = db.enqueue_items([("youtube:ramWait4", "https://youtu.be/ramWait4")])["added"][0]
    db.update_task(t4["id"], status="ready_to_download", reviewed=True, review_title="T4")
    worker._stage_tasks["upload"] = 999  # Simulate active upload occupying RAM disk
    wait_res = asyncio.run(worker._download_step())
    assert wait_res == 1.5
    worker._stage_tasks["upload"] = None


def test_api_check_ramdisk_endpoint(tmp_path: Path):
    app = create_app(
        db_path=tmp_path / "ram_api.db",
        downloads_dir=tmp_path / "downloads",
        cookies_dir=tmp_path / "cookies",
        start_worker=False,
    )
    ram_dir = tmp_path / "ramdisk_test"
    with TestClient(app) as client:
        r_bad = client.post("/api/settings/check-ramdisk", json={"ramdisk_path": "relative/path"})
        assert r_bad.status_code == 200
        assert r_bad.json()["ok"] is False

        r_ok = client.post("/api/settings/check-ramdisk", json={"ramdisk_path": str(ram_dir)})
        assert r_ok.status_code == 200
        data = r_ok.json()
        assert data["ok"] is True
        assert data["writable"] is True
        assert data["total_bytes"] > 0
        assert data["recommended_max_video_mb"] >= 128

        # Settings round-trip for ramdisk fields
        s = client.put(
            "/api/settings",
            json={
                "ramdisk_enabled": True,
                "ramdisk_path": str(ram_dir),
                "ramdisk_max_video_mb": 1536,
            },
        ).json()
        assert s["ramdisk_enabled"] is True
        assert s["ramdisk_path"] == str(ram_dir)
        assert s["ramdisk_max_video_mb"] == 1536


def test_startup_reconciles_missing_ramdisk_media_and_keeps_valid_local_media(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "startup_reconcile.db"
    dl_dir = tmp_path / "downloads"
    ram_dir = tmp_path / "ramdisk"

    db = Database(db_path)
    db.init()
    added = db.enqueue_items([
        ("youtube:lost1", "https://youtu.be/lost1"),
        ("youtube:lost2", "https://youtu.be/lost2"),
        ("youtube:kept3", "https://youtu.be/kept3"),
        ("youtube:lost4", "https://youtu.be/lost4"),
        ("youtube:nocov5", "https://youtu.be/nocov5"),
    ])["added"]
    t_ready_lost = added[0]["id"]
    t_uploading_lost = added[1]["id"]
    t_ready_ok = added[2]["id"]
    t_pending_lost = added[3]["id"]
    t_ready_no_cover = added[4]["id"]

    valid_vpath = _make_media(dl_dir, "kept3")
    dl_dir.mkdir(parents=True, exist_ok=True)
    no_cover_vpath = dl_dir / "nocov5.mp4"
    no_cover_vpath.write_bytes(b"video-without-cover")

    db.update_task(
        t_ready_lost,
        status="ready_to_upload",
        reviewed=True,
        review_title="Lost1",
        video_path=str(ram_dir / "lost1.mp4"),
    )
    db.update_task(
        t_uploading_lost,
        status="uploading",
        reviewed=True,
        review_title="Lost2",
        video_path=str(ram_dir / "lost2.mp4"),
    )
    db.update_task(
        t_ready_ok,
        status="ready_to_upload",
        reviewed=True,
        review_title="Kept3",
        video_path=str(valid_vpath),
    )
    db.update_task(
        t_pending_lost,
        status="pending",
        reviewed=False,
        video_path=str(ram_dir / "lost4.mp4"),
    )
    db.update_task(
        t_ready_no_cover,
        status="ready_to_upload",
        reviewed=True,
        review_title="NoCov5",
        video_path=str(no_cover_vpath),
    )
    db.close()

    monkeypatch.setattr("app.worker.is_valid_video", lambda p: p.is_file() and p.stat().st_size > 0)

    app = create_app(
        db_path=db_path,
        downloads_dir=dl_dir,
        cookies_dir=tmp_path / "cookies",
        start_worker=False,
    )
    with TestClient(app) as client:
        state = client.get("/api/state").json()
        by_id = {item["id"]: item for item in state["queue"]}

        assert by_id[t_ready_lost]["status"] == "ready_to_download"
        assert by_id[t_ready_lost]["video_path"] == ""

        assert by_id[t_uploading_lost]["status"] == "ready_to_download"
        assert by_id[t_uploading_lost]["video_path"] == ""

        assert by_id[t_ready_no_cover]["status"] == "ready_to_download"
        assert by_id[t_ready_no_cover]["video_path"] == ""

        assert by_id[t_ready_ok]["status"] == "ready_to_upload"
        assert by_id[t_ready_ok]["video_path"] == str(valid_vpath)

        assert by_id[t_pending_lost]["status"] == "pending"
        assert by_id[t_pending_lost]["video_path"] == ""


def test_download_step_reconciles_missing_ready_to_upload_during_cooldown(tmp_path: Path, monkeypatch):
    from datetime import datetime, timedelta

    db = Database(tmp_path / "runtime_reconcile.db")
    db.init()
    db.update_settings({"require_review": False, "auto_predownload": True})
    dl_dir = tmp_path / "downloads"
    ram_dir = tmp_path / "ramdisk"
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")
    worker.cooldown_until = datetime.now() + timedelta(minutes=5)

    task = db.enqueue_items([("youtube:gone1", "https://youtu.be/gone1")])["added"][0]
    tid = task["id"]
    db.update_task(
        tid,
        status="ready_to_upload",
        reviewed=True,
        original_title="Gone1",
        review_title="Gone1",
        video_path=str(ram_dir / "gone1.mp4"),
    )

    download_calls = 0

    async def fake_download(url, *, downloads_dir, **kw):
        nonlocal download_calls
        download_calls += 1
        v = _make_media(Path(downloads_dir), "gone1")
        return {"ok": True, "video_path": str(v), "video_id": "gone1", "skipped": False}

    monkeypatch.setattr("app.worker.download_video", fake_download)
    monkeypatch.setattr("app.worker.is_valid_video", lambda p: p.is_file() and p.stat().st_size > 0)

    asyncio.run(worker._download_step())

    assert download_calls == 1
    refreshed = db.get_task(tid)
    assert refreshed is not None
    assert refreshed["status"] == "ready_to_upload"
    assert Path(refreshed["video_path"]).is_file()
    db.close()


def test_worker_uncertain_submit_no_retry_and_ai_auth_pauses_queue(tmp_path: Path, monkeypatch):
    from bilibili_api.video_uploader import VideoUploaderEvents
    from PIL import Image
    from app.core.cookies import save_bilibili_credential
    from app.core.upload import upload_video

    # 1. upload_video marks transient error after PRE_SUBMIT as uncertain_submit (no auto-retry)
    cdir = tmp_path / "cookies"
    save_bilibili_credential(sessdata="sess", bili_jct="jct", cookies_dir=cdir)
    vpath = tmp_path / "sub1.mp4"
    cpath = tmp_path / "sub1.png"
    vpath.write_bytes(b"mp4")
    Image.new("RGB", (2, 2), color=(0, 0, 255)).save(cpath)

    class SubmitCrashUploader:
        def __init__(self, pages, meta, cred):
            self.handlers = {}

        def on(self, name):
            def deco(fn):
                self.handlers[name] = fn
                return fn
            return deco

        async def abort(self):
            pass

        async def start(self):
            h = self.handlers["__ALL__"]
            await h({"name": VideoUploaderEvents.PRE_SUBMIT.value, "data": ({},)})
            raise TimeoutError("Connection timed out waiting for submit response")

    monkeypatch.setattr("bilibili_api.video_uploader.VideoUploader", SubmitCrashUploader)
    monkeypatch.setattr("app.core.bili_auth._configure_bili_network", lambda **kw: None)

    up_res = asyncio.run(
        upload_video(
            video_path=str(vpath),
            title="Submit Race",
            description="D",
            tags=["标签"],
            tid=171,
            source_url="https://youtu.be/sub1",
            cookies_dir=cdir,
        )
    )
    assert up_res["ok"] is False
    assert up_res["error_kind"] == "uncertain_submit"
    assert up_res["uncertain_submit"] is True

    db = Database(tmp_path / "ai_auth.db")
    db.init()
    db.update_settings({"require_review": False, "max_retries": 3})
    worker = QueueWorker(db, downloads_dir=tmp_path / "dl", cookies_dir=cdir)
    t_sub = db.enqueue_items([("youtube:sub1", "https://youtu.be/sub1")])["added"][0]
    db.update_task(t_sub["id"], status="ready_to_upload", reviewed=True, video_path=str(vpath))
    worker._handle_failure(
        t_sub["id"],
        up_res["error"],
        db.get_settings(),
        explicit_kind=up_res["error_kind"],
        stage="upload",
        retry_status="ready_to_upload",
    )
    sub_final = db.get_task(t_sub["id"])
    assert sub_final["status"] == "failed"
    assert sub_final["error_kind"] == "uncertain_submit"
    assert sub_final["retry_count"] == 0
    assert worker.paused is False

    # 2. AI 402/auth failure pauses queue immediately without failing remaining pending tasks
    added = db.enqueue_items([
        ("youtube:ai1", "https://youtu.be/ai1"),
        ("youtube:ai2", "https://youtu.be/ai2"),
    ])["added"]
    t_ai1, t_ai2 = added[0], added[1]

    async def fake_extract(url, **kw):
        return {"ok": True, "url": url, "title": "Orig", "description": "D", "tags": ["t"], "thumbnail": ""}

    async def fake_ai_402(**kw):
        return {"ok": False, "error": "Error code: 402 - Insufficient Balance"}

    monkeypatch.setattr("app.worker.extract_meta", fake_extract)
    monkeypatch.setattr("app.worker.async_rewrite_and_recommend", fake_ai_402)
    asyncio.run(worker._run_preprocess_one(t_ai1, db.get_settings()))

    assert worker.paused is True
    assert "AI 接口" in worker.pause_reason
    assert db.get_task(t_ai1["id"])["status"] == "failed"
    assert db.get_task(t_ai1["id"])["error_kind"] == "fatal_ai_auth"
    assert db.get_task(t_ai2["id"])["status"] == "pending"
    db.close()


def test_ramdisk_evacuation_disk_space_guard_orphan_cleanup_and_logs(tmp_path: Path, monkeypatch):
    import logging
    from collections import namedtuple

    Usage = namedtuple("Usage", ["total", "used", "free"])
    gib = 1024 ** 3

    db_path = tmp_path / "ops.db"
    dl_dir = tmp_path / "downloads"
    ram_dir = tmp_path / "ramdisk"
    db = Database(db_path)
    db.init()
    db.update_settings({
        "require_review": False,
        "ramdisk_enabled": True,
        "ramdisk_path": str(ram_dir),
    })
    worker = QueueWorker(db, downloads_dir=dl_dir, cookies_dir=tmp_path / "cookies")
    worker._known_download_dirs.add(ram_dir)

    # 1. Failed upload on RAM disk evacuates video + cover to local downloads_dir
    v_ram = _make_media(ram_dir, "evac1")
    t1 = db.enqueue_items([("youtube:evac1", "https://youtu.be/evac1")])["added"][0]
    db.update_task(
        t1["id"],
        status="ready_to_upload",
        reviewed=True,
        review_title="Evac1",
        video_path=str(v_ram),
    )

    async def fake_upload_fail(**kw):
        return {"ok": False, "error": "视频文件格式不支持", "error_kind": "fatal"}

    monkeypatch.setattr("app.worker.is_valid_video", lambda p: p.is_file())
    monkeypatch.setattr("app.worker.upload_video", fake_upload_fail)
    monkeypatch.setattr("app.worker.check_and_refresh_bilibili_cookie", lambda **kw: asyncio.sleep(0))
    monkeypatch.setattr("app.core.storage.shutil.disk_usage", lambda p: Usage(10 * gib, 0, 10 * gib))

    asyncio.run(worker._run_upload_one(db.get_task(t1["id"]), db.get_settings()))
    t1_after = db.get_task(t1["id"])
    assert t1_after["status"] == "failed"
    assert not v_ram.exists()
    assert not (ram_dir / "evac1.webp").exists()
    assert Path(t1_after["video_path"]).parent == dl_dir.resolve()
    assert (dl_dir / "evac1.mp4").is_file()
    assert (dl_dir / "evac1.webp").is_file()

    # 2. Low local disk space pauses queue before download
    t2 = db.enqueue_items([("youtube:lowdisk2", "https://youtu.be/lowdisk2")])["added"][0]
    db.update_task(t2["id"], status="ready_to_download", reviewed=True, review_title="LowDisk")
    db.update_settings({"ramdisk_enabled": False})
    monkeypatch.setattr("app.core.storage.shutil.disk_usage", lambda p: Usage(10 * gib, 9 * gib, 100 * 1024 * 1024))

    asyncio.run(worker._run_download_one(db.get_task(t2["id"]), db.get_settings()))
    t2_after = db.get_task(t2["id"])
    assert t2_after["status"] == "ready_to_download"
    assert t2_after["error_kind"] == "disk_full"
    assert worker.paused is True
    db.close()

    # 3. API endpoints: retry conflict -> 409, orphan cleanup preserves protected media & removes orphans, logs + tracebacks
    app = create_app(
        db_path=db_path,
        downloads_dir=dl_dir,
        cookies_dir=tmp_path / "cookies",
        start_worker=False,
    )
    with TestClient(app) as client:
        # Create orphan file alongside evac1 (protected by failed task with video_path)
        orphan = dl_dir / "orphan999.mp4"
        orphan.write_bytes(b"orphan-data")
        dry = client.post("/api/storage/cleanup-orphans", params={"dry_run": "true"}).json()
        assert dry["count"] == 1
        assert orphan.exists()

        cleaned = client.post("/api/storage/cleanup-orphans").json()
        assert cleaned["count"] == 1
        assert not orphan.exists()
        assert (dl_dir / "evac1.mp4").exists()

        # Retry conflict when done task shares same video_id
        t_dup = app.state.db.enqueue_items([("youtube:evac1", "https://youtu.be/evac1")])["added"][0]
        app.state.db.update_task(t_dup["id"], status="done", bvid="BV1KEEP")
        r_conflict = client.post(f"/api/tasks/{t1['id']}/retry", json={"re_review": False})
        assert r_conflict.status_code == 409

        # Ring log captures exception traceback and rotating file log exists
        try:
            1 / 0
        except ZeroDivisionError:
            logging.getLogger("app.test_tb").exception("traceback-probe")
        logs = client.get("/api/logs").json()["items"]
        assert any("ZeroDivisionError" in item["message"] for item in logs)

    assert (tmp_path / "logs" / "bilisync.log").is_file()




