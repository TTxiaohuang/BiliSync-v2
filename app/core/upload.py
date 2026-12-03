"""Bilibili video uploader with curl_cffi impersonation and error classification."""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.config import COOKIES_DIR
from app.core.ai import filter_valid_tags
from app.core.cookies import cookie_path, parse_cookie_pairs
from app.core.ytdlp import VIDEO_EXTS, find_cover_for_video

logger = logging.getLogger(__name__)

_AUTH_OR_RISK_KEYWORDS = (
    "未登录", "登录失效", "账号未登录", "sessdata", "bili_jct", "csrf",
    "-101", "-111", "21001", "21002", "21015", "风控", "验证码", "封禁",
    "权限不足", "禁止投稿", "实名认证",
)

_TRANSIENT_KEYWORDS = (
    "429", "too many requests", "频率", "频繁", "timeout", "timed out",
    "could not resolve", "connection reset", "connection was reset",
    "recv failure", "ssl", "dns", "curl: (6)", "curl: (28)", "curl: (35)",
    "分片连续失败", "502", "503", "504", "网络不稳定",
)


def classify_error(error_msg: str) -> str:
    """Classify errors into 'fatal_auth', 'transient', or 'fatal'."""
    low = (error_msg or "").lower()
    if any(kw in low for kw in _AUTH_OR_RISK_KEYWORDS):
        return "fatal_auth"
    if any(kw in low for kw in _TRANSIENT_KEYWORDS):
        return "transient"
    return "fatal"


def _setup_anti_bot() -> None:
    try:
        import curl_cffi  # noqa: F401
        from bilibili_api import request_settings, select_client

        select_client("curl_cffi")
        request_settings.set("impersonate", "chrome131")
    except Exception as exc:
        logger.warning("curl_cffi 浏览器伪装启用失败（降级默认客户端）: %s", exc)


def _build_credential(cookies_file: Path):
    from bilibili_api.utils.network import Credential

    pairs = parse_cookie_pairs(cookies_file)
    sessdata = pairs.get("SESSDATA")
    if not sessdata:
        raise ValueError("未找到 SESSDATA，请先导入有效的 B 站 Cookies")
    return Credential(
        sessdata=sessdata,
        bili_jct=pairs.get("bili_jct"),
        buvid3=pairs.get("buvid3") or pairs.get("BUVID3"),
        dedeuserid=pairs.get("DedeUserID") or pairs.get("dedeuserid"),
    )


async def upload_video(
    *,
    video_path: str,
    title: str,
    description: str,
    tags: list[str],
    tid: int,
    source_url: str,
    cookies_dir: Path = COOKIES_DIR,
    proxy: str = "",
    on_progress: Callable[[int, str], object] | None = None,
) -> dict[str, Any]:
    """Upload a single repost (copyright=2) video to Bilibili."""
    from bilibili_api import request_settings
    from bilibili_api.video_uploader import VideoMeta, VideoUploader, VideoUploaderEvents, VideoUploaderPage

    cookies_file = cookie_path("bilibili", cookies_dir)
    if not cookies_file.exists():
        return {"ok": False, "error": "未找到 B 站 Cookies 文件（未登录）", "error_kind": "fatal_auth"}

    vpath = Path(video_path)
    if not vpath.is_file() or vpath.suffix.lower() not in VIDEO_EXTS:
        return {"ok": False, "error": f"视频文件无效或不存在: {video_path}", "error_kind": "fatal"}

    cover = find_cover_for_video(vpath)
    if not cover:
        return {"ok": False, "error": f"未找到封面文件（同目录缺少 {vpath.stem.split('.')[0]}.webp/.jpg）", "error_kind": "fatal"}

    request_settings.set_proxy(proxy or "")
    request_settings.set_timeout(600)
    _setup_anti_bot()

    try:
        credential = _build_credential(cookies_file)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "error_kind": "fatal_auth"}

    safe_title = (title or "未命名视频")[:80]
    safe_desc = (description or "")[:2000]
    safe_tags = filter_valid_tags(tags)

    meta = VideoMeta(
        tid=int(tid or 171),
        title=safe_title,
        desc=safe_desc,
        tags=safe_tags,
        original=False,
        source=source_url,
        cover=str(cover),
    )
    page = VideoUploaderPage(path=str(vpath.resolve()), title=safe_title, description=safe_desc)
    uploader = VideoUploader([page], meta, credential)

    chunk_fails = 0
    chunk_aborted = False

    async def _report(pct: int, msg: str) -> None:
        if not on_progress:
            return
        try:
            ret = on_progress(pct, msg)
            if ret is not None and hasattr(ret, "__await__"):
                await ret
        except Exception as exc:
            logger.debug("上传进度回调异常: %s", exc)

    @uploader.on("__ALL__")
    async def _on_event(data: dict[str, Any]) -> None:
        nonlocal chunk_fails, chunk_aborted
        name = data.get("name", "")
        if name == "CHUNK_FAILED":
            chunk_fails += 1
            if chunk_fails >= 5 and not chunk_aborted:
                chunk_aborted = True
                await uploader.abort()
            return

        ev_type = data.get("event")
        if ev_type == VideoUploaderEvents.PRE_CHUNK.value:
            if chunk_aborted:
                await uploader.abort()
                return
            idx = data.get("chunk_idx", 0)
            total = max(1, data.get("total_chunks", 1))
            pct = min(98, int((idx / total) * 100))
            await _report(pct, f"正在上传分片 {pct}%")
        elif ev_type == VideoUploaderEvents.PRE_COVER.value:
            await _report(99, "正在上传封面...")
        elif ev_type == VideoUploaderEvents.PRE_SUBMIT.value:
            await _report(99, "正在提交稿件...")

    try:
        await _report(0, "开始上传到 B 站...")
        res = await uploader.start()
        if chunk_aborted:
            raise RuntimeError(f"分片连续失败 {chunk_fails} 次，网络不稳定")
        bvid = str(res.get("bvid") or "")
        aid = str(res.get("aid") or "")
        await _report(100, f"上传成功 {bvid}")
        return {"ok": True, "bvid": bvid, "aid": aid}
    except Exception as exc:
        err = str(exc) or type(exc).__name__
        return {"ok": False, "error": err, "error_kind": classify_error(err)}
