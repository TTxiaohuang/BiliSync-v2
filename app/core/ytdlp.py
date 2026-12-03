"""yt-dlp wrapper: URL parsing, metadata, batch playlist/channel import, download & ffprobe validation."""
from __future__ import annotations

import json
import logging
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.config import COOKIES_DIR, DOWNLOADS_DIR, find_tool
from app.core.cmd import CommandTimeoutError, run_command, run_command_sync
from app.core.cookies import cookie_path

logger = logging.getLogger(__name__)

META_TIMEOUT = 120
BATCH_TIMEOUT = 300
VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".flv")
COVER_EXTS = (".webp", ".jpg", ".jpeg", ".png")
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]")


def classify_url(url: str) -> str:
    """Return 'playlist', 'channel', or 'single'."""
    raw = (url or "").strip()
    parsed = urlparse(raw)
    qs = parse_qs(parsed.query)
    path = (parsed.path or "").lower()

    list_id = (qs.get("list") or [""])[0].strip()
    # Any real YouTube playlist (including watch?v=...&list=PL...), excluding auto-generated Mix/Radio (RD...)
    if list_id and not list_id.upper().startswith("RD"):
        return "playlist"
    if "/playlist" in path:
        return "playlist"
    if any(seg in path for seg in ("/@", "/channel/", "/c/", "/user/")):
        return "channel"
    return "single"


def extract_video_id(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return "unknown"
    try:
        parsed = urlparse(raw)
        host = (parsed.netloc or "").lower()
        parts = [p for p in parsed.path.split("/") if p]
        if "youtu.be" in host and parts:
            return _sanitize_id(parts[0])
        if "youtube.com" in host or "youtube-nocookie.com" in host:
            v = parse_qs(parsed.query).get("v", [""])[0]
            if v:
                return _sanitize_id(v)
            if len(parts) > 1 and parts[0] in {"shorts", "embed", "live"}:
                return _sanitize_id(parts[1])
    except Exception:
        pass
    return "unknown"


def _sanitize_id(raw_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("", raw_id or "")
    return cleaned or "unknown"


def normalized_video_key(url: str) -> str:
    vid = extract_video_id(url)
    if vid != "unknown":
        return f"youtube:{vid}"
    return (url or "").strip().rstrip("/")


def _format_ytdlp_error(stderr_bytes: bytes, fallback: str) -> str:
    text = stderr_bytes.decode(errors="replace").strip()
    if not text:
        return fallback
    err_lines = [line.strip() for line in text.splitlines() if "ERROR:" in line]
    if err_lines:
        msg = err_lines[-1]
        if "not made this video available in your country" in msg.lower():
            return f"{msg}（当前代理/网络地区版权受限，请切换代理节点后重试）"
        return msg[:400]
    return text[-400:]


def _proxy_env(proxy: str = "") -> dict[str, str] | None:
    if not proxy:
        return None
    env = os.environ.copy()
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env[k] = proxy
    return env


def build_ytdlp_cmd(*extra_args: str, url: str = "", cookies_dir: Path = COOKIES_DIR) -> list[str]:
    deno = find_tool("deno")
    ffmpeg = find_tool("ffmpeg")
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--remote-components", "ejs:github",
        "--js-runtimes", f"deno:{deno}",
    ]
    if Path(ffmpeg).is_file():
        cmd.extend(["--ffmpeg-location", str(Path(ffmpeg).parent)])
    cmd.extend(extra_args)

    yt_cookie = cookie_path("youtube", cookies_dir)
    if yt_cookie.exists():
        cmd.extend(["--cookies", str(yt_cookie)])
    else:
        cmd.extend(["--cookies-from-browser", "edge"])

    if url:
        cmd.append(url)
    return cmd


def _is_split_stream_file(path: Path) -> bool:
    parts = path.stem.split(".")
    return len(parts) > 1 and parts[-1].startswith("f") and parts[-1][1:].isdigit()


def check_has_video_track(path: Path) -> bool | None:
    """Tri-state ffprobe check: True=has video, False=corrupt/audio-only, None=ffprobe unavailable."""
    try:
        res = run_command_sync(
            [
                find_tool("ffprobe"), "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=codec_type",
                "-of", "csv=p=0",
                str(path),
            ],
            timeout=10,
        )
    except (FileNotFoundError, CommandTimeoutError, OSError) as exc:
        logger.warning("ffprobe 无法判定视频轨 (%s): %s", path.name, exc)
        return None
    return res.returncode == 0 and res.stdout.decode(errors="replace").strip() != ""


def is_valid_video(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    if path.suffix.lower() not in VIDEO_EXTS or _is_split_stream_file(path):
        return False
    track = check_has_video_track(path)
    if track is False:
        return False
    return True


def find_existing_video(video_id: str, downloads_dir: Path = DOWNLOADS_DIR) -> Path | None:
    safe_id = _sanitize_id(video_id)
    if safe_id == "unknown" or not downloads_dir.exists():
        return None
    for f in downloads_dir.glob(f"{safe_id}.*"):
        if is_valid_video(f):
            return f
    return None


def find_cover_for_video(video_path: Path) -> Path | None:
    base_id = video_path.stem.split(".")[0]
    for ext in COVER_EXTS:
        cand = video_path.parent / f"{base_id}{ext}"
        if cand.is_file():
            return cand
    return None


def cleanup_media_files(video_path: str | Path, downloads_dir: Path = DOWNLOADS_DIR) -> list[str]:
    """Delete downloaded video, its cover, and any .part remnants safely inside downloads_dir."""
    if not video_path:
        return []
    path = Path(video_path)
    base_dir = downloads_dir.resolve()
    base_id = path.stem.split(".")[0]
    removed: list[str] = []
    if not base_id or not base_dir.exists():
        return removed
    for candidate in base_dir.glob(f"{base_id}.*"):
        try:
            resolved = candidate.resolve()
            if not resolved.is_relative_to(base_dir):
                continue
            if resolved.is_file():
                resolved.unlink()
                removed.append(resolved.name)
        except OSError as exc:
            logger.warning("清理文件失败 %s: %s", candidate, exc)
    return removed


def parse_progress_line(line: str) -> tuple[int, str] | None:
    if "[download]" not in line:
        return None
    pct_m = re.search(r"([\d.]+)%", line)
    if not pct_m:
        return None
    pct = min(99, max(0, int(float(pct_m.group(1)))))
    speed_m = re.search(r"at\s+([\d.]+\s*[KMGT]?i?B/s)", line)
    eta_m = re.search(r"ETA\s+(\S+)", line)
    parts = [f"正在下载 {pct}%"]
    if speed_m:
        parts.append(speed_m.group(1))
    if eta_m:
        parts.append(f"剩余 {eta_m.group(1)}")
    return pct, " · ".join(parts)


async def extract_meta(
    url: str,
    *,
    proxy: str = "",
    cookies_dir: Path = COOKIES_DIR,
) -> dict[str, Any]:
    cmd = build_ytdlp_cmd("--dump-single-json", "--skip-download", url=url, cookies_dir=cookies_dir)
    try:
        res = await run_command(cmd, env=_proxy_env(proxy), timeout=META_TIMEOUT)
    except CommandTimeoutError:
        return {"ok": False, "error": f"元数据提取超时（{META_TIMEOUT}秒），请检查网络或代理"}

    if res.returncode != 0:
        return {"ok": False, "error": _format_ytdlp_error(res.stderr, f"yt-dlp 提取失败 (code={res.returncode})")}
    try:
        meta = json.loads(res.stdout.decode(errors="replace"))
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"元数据 JSON 解析失败: {exc}"}
    if not isinstance(meta, dict):
        return {"ok": False, "error": "yt-dlp 未返回有效视频元数据"}

    return {
        "ok": True,
        "url": meta.get("webpage_url") or meta.get("original_url") or url,
        "title": meta.get("title") or "",
        "description": meta.get("description") or "",
        "tags": meta.get("tags") or [],
        "thumbnail": meta.get("thumbnail") or "",
    }


async def extract_batch_urls(
    url: str,
    *,
    limit: int = 0,
    proxy: str = "",
    cookies_dir: Path = COOKIES_DIR,
) -> list[tuple[str, str]]:
    """Extract (video_id_key, watch_url) pairs from a playlist or channel. limit=0 means unlimited."""
    target_url = url.strip()
    kind = classify_url(target_url)
    if kind == "playlist":
        list_id = (parse_qs(urlparse(target_url).query).get("list") or [""])[0].strip()
        if list_id:
            target_url = f"https://www.youtube.com/playlist?list={list_id}"
    elif kind == "channel" and "/@" in target_url and "/videos" not in target_url and "/shorts" not in target_url:
        target_url = target_url.rstrip("/") + "/videos"

    args = [
        "--flat-playlist",
        "--dump-single-json",
        "--skip-download",
        "--extractor-args", "youtubetab:skip=authcheck",
    ]
    if limit and limit > 0:
        args.extend(["--playlist-end", str(limit)])

    cmd = build_ytdlp_cmd(*args, url=target_url, cookies_dir=cookies_dir)
    try:
        res = await run_command(cmd, env=_proxy_env(proxy), timeout=BATCH_TIMEOUT)
    except CommandTimeoutError as exc:
        raise RuntimeError(f"批量链接解析超时（{BATCH_TIMEOUT}秒），请检查网络或代理") from exc

    if res.returncode != 0:
        raise RuntimeError(_format_ytdlp_error(res.stderr, f"批量解析失败 (code={res.returncode})"))

    try:
        data = json.loads(res.stdout.decode(errors="replace") or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"批量解析返回非法 JSON: {exc}") from exc

    entries = data.get("entries") if isinstance(data, dict) else []
    selected_entries = (entries or [])[:limit] if (limit and limit > 0) else (entries or [])
    results: list[tuple[str, str]] = []
    for entry in selected_entries:
        if not isinstance(entry, dict):
            continue
        vid = _sanitize_id(str(entry.get("id") or ""))
        if vid == "unknown":
            continue
        title = str(entry.get("title") or "")
        if vid == title:
            continue
        results.append((f"youtube:{vid}", f"https://www.youtube.com/watch?v={vid}"))

    if not results:
        raise RuntimeError("未从该链接中提取到可用视频")
    return results


async def download_video(
    url: str,
    *,
    downloads_dir: Path = DOWNLOADS_DIR,
    cookies_dir: Path = COOKIES_DIR,
    proxy: str = "",
    timeout: int = 2700,
    cancel_check: Callable[[], bool] | None = None,
    on_progress: Callable[[int, str], object] | None = None,
) -> dict[str, Any]:
    downloads_dir.mkdir(parents=True, exist_ok=True)
    video_id = extract_video_id(url)
    if video_id == "unknown":
        return {"ok": False, "error": f"无法从链接解析 YouTube 视频 ID: {url}"}

    existing = find_existing_video(video_id, downloads_dir)
    if existing and find_cover_for_video(existing):
        return {"ok": True, "video_path": str(existing), "video_id": video_id, "skipped": True}

    # Clean up partial or audio-only remnants before downloading fresh.
    for f in downloads_dir.glob(f"{video_id}.*"):
        if f != existing and (f.suffix.lower() == ".part" or _is_split_stream_file(f)):
            try:
                f.unlink()
            except OSError:
                pass

    cmd = build_ytdlp_cmd(
        "-o", str(downloads_dir / f"{video_id}.%(ext)s"),
        "--write-thumbnail",
        url=url,
        cookies_dir=cookies_dir,
    )

    async def _on_line(line: str) -> None:
        if not on_progress:
            return
        parsed = parse_progress_line(line)
        if parsed:
            pct, msg = parsed
            ret = on_progress(pct, msg)
            if ret is not None and hasattr(ret, "__await__"):
                await ret

    try:
        res = await run_command(
            cmd,
            env=_proxy_env(proxy),
            timeout=timeout,
            cancel_check=cancel_check,
            on_line=_on_line,
            stream="stderr",
        )
    except CommandTimeoutError:
        return {"ok": False, "error": f"下载超时（超过 {timeout // 60} 分钟）"}

    if res.cancelled:
        return {"ok": False, "cancelled": True, "error": "任务已取消"}

    if res.returncode != 0:
        return {"ok": False, "error": _format_ytdlp_error(res.stderr, f"yt-dlp 下载失败 (code={res.returncode})")}

    final_video = find_existing_video(video_id, downloads_dir)
    if not final_video:
        return {"ok": False, "error": "下载完成但未检测到包含视频轨的有效视频文件"}

    return {"ok": True, "video_path": str(final_video), "video_id": video_id, "skipped": False}
