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

    def fake_ai(**kw):
        return {"ok": True, "title": "AI Title", "description": "AI Desc", "tags": ["标签1", "标签2"], "tid": 171, "tid_reason": "电竞"}

    async def fake_download(url, **kw):
        v = _make_media(dl_dir, "vid1")
        return {"ok": True, "video_path": str(v), "video_id": "vid1", "skipped": False}

    async def fake_upload(**kw):
        assert kw["title"] == "Edited Title"
        assert kw["tid"] == 17
        return {"ok": True, "bvid": "BV1TEST", "aid": "123"}

    monkeypatch.setattr("app.worker.extract_meta", fake_extract)
    monkeypatch.setattr("app.worker.rewrite_and_recommend", fake_ai)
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
        assert worker._review_countdown_paused is True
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

        # Settings update
        s = client.put("/api/settings", json={"upload_interval_minutes": 15, "require_review": False}).json()
        assert s["upload_interval_minutes"] == 15
        assert s["require_review"] is False
