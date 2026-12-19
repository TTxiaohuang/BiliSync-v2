"""yt-dlp wrapper: URL parsing, metadata, batch import, resumable download & ffprobe validation."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse, urlunparse

from app.config import COOKIES_DIR, DOWNLOADS_DIR, YOUTUBE_QUALITY_OPTIONS, find_tool
from app.core.cmd import CommandTimeoutError, run_command, run_command_sync
from app.core.cookies import cookie_path, test_youtube_cookie
from app.core.pot import DEFAULT_POT_URL, find_pot_plugin_dir
from app.core.utils import build_proxy_env, maybe_await

logger = logging.getLogger(__name__)

META_TIMEOUT = 120
ESTIMATE_SIZE_TIMEOUT = 45
BATCH_TIMEOUT = 300
COVER_ONLY_TIMEOUT = 90
VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".flv")
COVER_EXTS = (".webp", ".jpg", ".jpeg", ".png")
_AUDIO_EXTS = (".m4a", ".opus", ".ogg", ".mp3", ".aac", ".flac", ".wav")
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]")

_YT_AUTH_BOT_HINTS = (
    "sign in to confirm you",
    "not a bot",
    "cookies are no longer valid",
    "use --cookies-from-browser or --cookies",
    "youtube 登录态失效",
)
_RESUME_CORRUPT_HINTS = (
    "http error 416",
    "range not satisfiable",
    "unable to resume",
)
_DEST_RE = re.compile(r"\[download\]\s+Destination:\s+(.+)")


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


def _decode_subprocess_output(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return data.decode("gbk")
        except UnicodeDecodeError:
            return data.decode("utf-8", errors="replace")


def _format_ytdlp_error(stderr_bytes: bytes, fallback: str) -> str:
    text = _decode_subprocess_output(stderr_bytes).strip()
    if not text:
        return fallback
    err_lines = [line.strip() for line in text.splitlines() if "ERROR:" in line]
    if err_lines:
        msg = err_lines[-1]
        low = msg.lower()
        if "not made this video available in your country" in low:
            return f"{msg}（当前代理/网络地区版权受限，请切换代理节点后重试）"
        if "sign in to confirm you" in low or "not a bot" in low or "cookies are no longer valid" in low:
            return f"{msg[:320]}（YouTube 登录态失效或触发人机验证，请通过无痕窗口重新导出 YouTube Cookies 或切换代理节点）"
        return msg[:400]
    return text[-400:]


def _is_youtube_auth_or_bot_error(error_msg: str) -> bool:
    low = (error_msg or "").lower()
    return any(hint in low for hint in _YT_AUTH_BOT_HINTS)


def _is_resume_corrupt_error(error_msg: str) -> bool:
    low = (error_msg or "").lower()
    return any(hint in low for hint in _RESUME_CORRUPT_HINTS)


def _quality_args(quality: str) -> list[str]:
    q = (quality or "best").strip().lower()
    if q not in YOUTUBE_QUALITY_OPTIONS or q == "best":
        return [
            "-f", "bv*+ba[format_note!*=?dubbed]/bv*+ba/b",
            "-S", "lang",
        ]
    if q == "1080p":
        return [
            "-f", "bv*[height<=1080]+ba[format_note!*=?dubbed]/bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
            "-S", "lang",
        ]
    if q == "mp4_best":
        return [
            "-f", "bv*+ba[format_note!*=?dubbed]/bv*+ba/b",
            "-S", "lang,vcodec:h264,res,acodec:m4a",
            "--merge-output-format", "mp4",
        ]
    if q == "mp4_1080p":
        return [
            "-f", "bv*[height<=1080]+ba[format_note!*=?dubbed]/bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
            "-S", "lang,vcodec:h264,res,acodec:m4a",
            "--merge-output-format", "mp4",
        ]
    return []


def _build_ytdlp_env(proxy: str, aria2c_path: str = "") -> dict[str, str] | None:
    env = build_proxy_env(proxy)
    if aria2c_path and Path(aria2c_path).is_file():
        if env is None:
            env = os.environ.copy()
        tool_dir = str(Path(aria2c_path).parent)
        cur_path = env.get("PATH", "")
        if tool_dir.lower() not in cur_path.lower():
            env["PATH"] = f"{tool_dir}{os.pathsep}{cur_path}" if cur_path else tool_dir
    return env


@dataclass(frozen=True)
class YtDlpOptions:
    """Bundled runtime options for yt-dlp commands."""

    proxy: str = ""
    cookies_dir: Path = COOKIES_DIR
    cookie_mode: str = "auto"
    pot_enabled: bool = True
    pot_base_url: str = DEFAULT_POT_URL
    quality: str = "best"

    @classmethod
    def from_settings(cls, settings: dict[str, Any], cookies_dir: Path = COOKIES_DIR) -> YtDlpOptions:
        raw_quality = str(settings.get("youtube_quality") or "best").strip().lower()
        return cls(
            proxy=str(settings.get("proxy") or ""),
            cookies_dir=cookies_dir,
            cookie_mode=str(settings.get("youtube_cookie_mode") or "auto"),
            pot_enabled=bool(settings.get("pot_enabled", True)),
            pot_base_url=str(settings.get("pot_base_url") or DEFAULT_POT_URL),
            quality=raw_quality if raw_quality in YOUTUBE_QUALITY_OPTIONS else "best",
        )

    def without_cookies(self) -> YtDlpOptions:
        return YtDlpOptions(
            proxy=self.proxy,
            cookies_dir=self.cookies_dir,
            cookie_mode="none",
            pot_enabled=self.pot_enabled,
            pot_base_url=self.pot_base_url,
            quality=self.quality,
        )


def build_ytdlp_cmd(
    *extra_args: str,
    url: str = "",
    options: YtDlpOptions | None = None,
    cookies_dir: Path = COOKIES_DIR,
    cookie_mode: str = "auto",
    pot_enabled: bool = True,
    pot_base_url: str = DEFAULT_POT_URL,
    purpose: str = "download",
) -> list[str]:
    opts = options or YtDlpOptions(
        cookies_dir=cookies_dir,
        cookie_mode=cookie_mode,
        pot_enabled=pot_enabled,
        pot_base_url=pot_base_url,
    )
    deno = find_tool("deno")
    ffmpeg = find_tool("ffmpeg")
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--js-runtimes", f"deno:{deno}",
    ]
    if purpose == "download":
        cmd.extend(["--remote-components", "ejs:github"])
    if Path(ffmpeg).is_file():
        cmd.extend(["--ffmpeg-location", str(Path(ffmpeg).parent)])
    if opts.pot_enabled and opts.pot_base_url:
        plugin_dir = find_pot_plugin_dir()
        if plugin_dir is not None:
            cmd.extend(["--plugin-dirs", str(plugin_dir)])
        cmd.extend(["--extractor-args", f"youtubepot-bgutilhttp:base_url={opts.pot_base_url.strip().rstrip('/')}"])
        # Use smart on-demand PO Token fetching (avoid forcing fetch_pot=always on metadata/list scans).
        if purpose == "download":
            cmd.extend(["--extractor-args", "youtube:fetch_pot=auto"])
    elif not opts.pot_enabled:
        cmd.extend(["--extractor-args", "youtube:fetch_pot=never"])
    cmd.extend(extra_args)

    mode = (opts.cookie_mode or "auto").strip().lower()
    yt_cookie = cookie_path("youtube", opts.cookies_dir)
    if mode == "file_only":
        if yt_cookie.exists():
            cmd.extend(["--cookies", str(yt_cookie)])
    elif mode == "auto":
        if yt_cookie.exists() and test_youtube_cookie(opts.cookies_dir).get("ok"):
            cmd.extend(["--cookies", str(yt_cookie)])
    # mode == "none": omit cookies completely and rely on PO Token provider

    if url:
        cmd.extend(["--", url])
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


def cleanup_media_by_id(
    video_id: str,
    downloads_dir: Path = DOWNLOADS_DIR,
    *,
    incomplete_only: bool = False,
) -> list[str]:
    """Delete media remnants for video_id safely inside downloads_dir.

    When incomplete_only=True and a valid complete video exists, keeps the valid
    video + cover and only removes .part / split-stream remnants. If no valid
    video exists, removes all remnants (including orphaned thumbnails).
    """
    safe_id = _sanitize_id(video_id)
    base_dir = downloads_dir.resolve()
    removed: list[str] = []
    if safe_id == "unknown" or not base_dir.exists():
        return removed

    valid_video = find_existing_video(safe_id, base_dir) if incomplete_only else None
    keep_set: set[Path] = set()
    if valid_video is not None:
        keep_set.add(valid_video.resolve())
        cover = find_cover_for_video(valid_video)
        if cover is not None:
            keep_set.add(cover.resolve())

    for candidate in base_dir.glob(f"{safe_id}.*"):
        try:
            resolved = candidate.resolve()
            if not resolved.is_relative_to(base_dir):
                continue
            if resolved in keep_set:
                continue
            if resolved.is_file():
                resolved.unlink()
                removed.append(resolved.name)
        except OSError as exc:
            logger.warning("清理文件失败 %s: %s", candidate, exc)
    return removed


def cleanup_media_files(
    video_path: str | Path,
    downloads_dir: Path = DOWNLOADS_DIR,
    *,
    incomplete_only: bool = False,
) -> list[str]:
    """Delete downloaded video, its cover, and any .part remnants safely inside downloads_dir."""
    if not video_path:
        return []
    path = Path(video_path)
    base_id = path.stem.split(".")[0]
    if not base_id:
        return []
    return cleanup_media_by_id(base_id, downloads_dir, incomplete_only=incomplete_only)


def _remove_partial_remnants(video_id: str, downloads_dir: Path, keep: Path | None = None) -> list[str]:
    removed: list[str] = []
    for f in downloads_dir.glob(f"{video_id}.*"):
        suf = f.suffix.lower()
        if f != keep and (
            suf in (".part", ".aria2", ".ytdl")
            or ".part" in f.name.lower()
            or _is_split_stream_file(f)
        ):
            try:
                f.unlink()
                removed.append(f.name)
            except OSError:
                pass
    return removed


_MERGE_TAGS = ("[Merger]", "[VideoRemuxer]", "[Fixup")
_ARIA2_LINE_RE = re.compile(
    r"\[#[0-9a-fA-F]+\s+.*?\((\d{1,3})%\)(?:.*?DL:(\S+))?(?:.*?ETA:([^\s\]]+))?"
)


def parse_progress_line(line: str) -> tuple[int, str] | None:
    if any(tag in line for tag in _MERGE_TAGS):
        return 98, "正在合并音视频..."
    if "[ThumbnailsConvertor]" in line:
        return 2, "正在转换封面格式..."
    if "[download]" not in line:
        aria_m = _ARIA2_LINE_RE.search(line)
        if not aria_m:
            return None
        pct = min(99, max(0, int(aria_m.group(1))))
        parts = [f"正在下载 {pct}%"]
        speed = (aria_m.group(2) or "").strip()
        if speed and speed != "0B":
            if not speed.lower().endswith("/s"):
                speed = f"{speed}/s"
            parts.append(speed)
        eta = (aria_m.group(3) or "").strip()
        if eta:
            parts.append(f"剩余 {eta}")
        return pct, " · ".join(parts)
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


class _DownloadProgressTracker:
    """Monotonic multi-track (cover -> video -> audio -> merger) progress tracker for yt-dlp stdout."""

    def __init__(self) -> None:
        self.stream_index = 0
        self.track_label = ""
        self.max_pct = 0

    def feed(self, line: str) -> tuple[int, str] | None:
        dest_m = _DEST_RE.search(line)
        if dest_m:
            dest_name = dest_m.group(1).strip().strip('"').strip("'")
            suffix = Path(dest_name).suffix.lower()
            if suffix in COVER_EXTS or suffix == ".avif":
                return None
            self.stream_index += 1
            if suffix in _AUDIO_EXTS or self.stream_index >= 2:
                self.track_label = "音频轨"
            else:
                self.track_label = "视频轨"
            return None

        if "[ThumbnailsConvertor]" in line:
            # yt-dlp runs FFmpegThumbnailsConvertorPP with when='before_dl', BEFORE video/audio download.
            target_pct = 2 if self.stream_index == 0 else 97
            self.max_pct = max(self.max_pct, target_pct)
            return self.max_pct, "正在转换封面格式..."

        if any(tag in line for tag in _MERGE_TAGS):
            self.max_pct = max(self.max_pct, 98)
            return self.max_pct, "正在合并音视频..."

        parsed = parse_progress_line(line)
        if not parsed:
            return None
        raw_pct, raw_msg = parsed

        if self.stream_index == 0:
            self.max_pct = max(self.max_pct, raw_pct)
            return self.max_pct, raw_msg

        pct_m = re.search(r"([\d.]+)%", line)
        track_pct = min(100, max(0, int(float(pct_m.group(1))))) if pct_m else raw_pct
        if self.stream_index == 1:
            overall = max(self.max_pct, min(85, int(track_pct * 0.85)))
        else:
            overall = max(self.max_pct, min(96, 86 + int(track_pct * 0.10)))
        self.max_pct = overall
        label = self.track_label or ("视频轨" if self.stream_index == 1 else "音频轨")
        msg = raw_msg.replace(f"正在下载 {raw_pct}%", f"正在下载{label} {track_pct}%", 1)
        return overall, msg


async def extract_meta(
    url: str,
    *,
    options: YtDlpOptions | None = None,
    proxy: str = "",
    cookies_dir: Path = COOKIES_DIR,
    cookie_mode: str = "auto",
    pot_enabled: bool = True,
    pot_base_url: str = DEFAULT_POT_URL,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    opts = options or YtDlpOptions(
        proxy=proxy,
        cookies_dir=cookies_dir,
        cookie_mode=cookie_mode,
        pot_enabled=pot_enabled,
        pot_base_url=pot_base_url,
    )

    async def _run_once(run_opts: YtDlpOptions) -> tuple[dict[str, Any], bool]:
        cmd = build_ytdlp_cmd(
            "--no-playlist",
            "--no-check-formats",
            "--dump-single-json",
            "--skip-download",
            url=url,
            options=run_opts,
            purpose="meta",
        )
        used_cookies = "--cookies" in cmd
        try:
            res = await run_command(
                cmd,
                env=build_proxy_env(run_opts.proxy),
                timeout=META_TIMEOUT,
                cancel_check=cancel_check,
            )
        except CommandTimeoutError:
            return {"ok": False, "error": f"元数据提取超时（{META_TIMEOUT}秒），请检查网络或代理"}, used_cookies

        if res.cancelled:
            return {"ok": False, "cancelled": True, "error": "任务已取消"}, used_cookies
        if res.returncode != 0:
            err = _format_ytdlp_error(res.stderr, f"yt-dlp 提取失败 (code={res.returncode})")
            return {"ok": False, "error": err}, used_cookies
        try:
            meta = json.loads(res.stdout.decode(errors="replace"))
        except json.JSONDecodeError as exc:
            return {"ok": False, "error": f"元数据 JSON 解析失败: {exc}"}, used_cookies
        if not isinstance(meta, dict):
            return {"ok": False, "error": "yt-dlp 未返回有效视频元数据"}, used_cookies

        live_status = str(meta.get("live_status") or "").strip().lower()
        if meta.get("is_live") is True or live_status == "is_live":
            return {"ok": False, "error": "该链接为正在进行的 YouTube 直播，暂不支持搬运直播流"}, used_cookies
        if live_status == "is_upcoming":
            return {"ok": False, "error": "该视频为尚未开播的首播/预约直播，请待开播结束后再搬运"}, used_cookies
        availability = str(meta.get("availability") or "").strip().lower()
        if availability in ("subscriber_only", "premium_only"):
            return {"ok": False, "error": f"该视频受会员/订阅权限限制（{availability}），无法搬运"}, used_cookies

        return {
            "ok": True,
            "url": meta.get("webpage_url") or meta.get("original_url") or url,
            "title": meta.get("title") or "",
            "description": meta.get("description") or "",
            "tags": meta.get("tags") or [],
            "thumbnail": meta.get("thumbnail") or "",
        }, used_cookies

    result, used_cookies = await _run_once(opts)
    if (
        not result.get("ok")
        and not result.get("cancelled")
        and used_cookies
        and (opts.cookie_mode or "auto").strip().lower() == "auto"
        and opts.pot_enabled
        and _is_youtube_auth_or_bot_error(result.get("error", ""))
    ):
        logger.warning("元数据提取携带 Cookies 触发验证/失效，自动降级为无 Cookie + PO Token 重试: %s", url)
        fallback_result, _ = await _run_once(opts.without_cookies())
        if fallback_result.get("ok") or fallback_result.get("cancelled"):
            return fallback_result
    return result


def _estimate_format_bytes(fmt: dict[str, Any], duration: float | None) -> int | None:
    for key in ("filesize", "filesize_approx"):
        raw = fmt.get(key)
        if isinstance(raw, (int, float)) and raw > 0:
            return int(raw)
    tbr = fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr")
    if isinstance(tbr, (int, float)) and tbr > 0 and duration and duration > 0:
        return int(tbr * 1000.0 / 8.0 * duration)
    return None


def _extract_estimated_bytes_from_meta(meta: dict[str, Any]) -> int | None:
    """Compute estimated total download bytes from yt-dlp JSON metadata."""
    raw_duration = meta.get("duration")
    duration = float(raw_duration) if isinstance(raw_duration, (int, float)) and raw_duration > 0 else None

    requested = meta.get("requested_formats")
    if isinstance(requested, list) and requested:
        total = 0
        known_count = 0
        for fmt in requested:
            if not isinstance(fmt, dict):
                continue
            est = _estimate_format_bytes(fmt, duration)
            if est is not None and est > 0:
                total += est
                known_count += 1
        if known_count > 0:
            return total

    return _estimate_format_bytes(meta, duration)


async def estimate_download_size(
    url: str,
    *,
    options: YtDlpOptions | None = None,
    proxy: str = "",
    cookies_dir: Path = COOKIES_DIR,
    cookie_mode: str = "auto",
    pot_enabled: bool = True,
    pot_base_url: str = DEFAULT_POT_URL,
    timeout: int = ESTIMATE_SIZE_TIMEOUT,
    cancel_check: Callable[[], bool] | None = None,
) -> int | None:
    """Best-effort pre-download size probe for the currently configured quality."""
    opts = options or YtDlpOptions(
        proxy=proxy,
        cookies_dir=cookies_dir,
        cookie_mode=cookie_mode,
        pot_enabled=pot_enabled,
        pot_base_url=pot_base_url,
    )

    async def _probe_once(run_opts: YtDlpOptions) -> tuple[int | None, str, bool, bool]:
        cmd = build_ytdlp_cmd(
            "--no-playlist",
            "--dump-single-json",
            "--skip-download",
            *_quality_args(run_opts.quality),
            url=url,
            options=run_opts,
            purpose="meta",
        )
        used_cookies = "--cookies" in cmd
        try:
            res = await run_command(
                cmd,
                env=build_proxy_env(run_opts.proxy),
                timeout=timeout,
                cancel_check=cancel_check,
            )
        except CommandTimeoutError:
            return None, "timeout", used_cookies, False
        if res.cancelled:
            return None, "", used_cookies, True
        if res.returncode != 0:
            err = _format_ytdlp_error(res.stderr, f"yt-dlp 探测体积失败 (code={res.returncode})")
            return None, err, used_cookies, False
        try:
            meta = json.loads(res.stdout.decode(errors="replace"))
        except json.JSONDecodeError:
            return None, "invalid json", used_cookies, False
        if not isinstance(meta, dict):
            return None, "invalid meta", used_cookies, False
        return _extract_estimated_bytes_from_meta(meta), "", used_cookies, False

    size_bytes, err, used_cookies, cancelled = await _probe_once(opts)
    if cancelled:
        return None
    if (
        size_bytes is None
        and err
        and used_cookies
        and (opts.cookie_mode or "auto").strip().lower() == "auto"
        and opts.pot_enabled
        and _is_youtube_auth_or_bot_error(err)
    ):
        size_bytes, _, _, _ = await _probe_once(opts.without_cookies())
    return size_bytes


_CHANNEL_TABS = ("/videos", "/shorts", "/streams", "/playlists", "/live", "/releases", "/podcasts")
_UNAVAILABLE_ENTRY_TITLES = frozenset({
    "[Private video]",
    "[Deleted video]",
    "Private video",
    "Deleted video",
    "[私享视频]",
    "[已删除视频]",
    "[非公開動画]",
    "[削除された動画]",
})


def _normalize_channel_url(raw_url: str) -> str:
    parsed = urlparse((raw_url or "").strip())
    raw_path = (parsed.path or "").rstrip("/")
    path_lower = raw_path.lower()
    if path_lower.endswith("/featured"):
        new_path = raw_path[: -len("/featured")] + "/videos"
    elif any(path_lower.endswith(tab) for tab in _CHANNEL_TABS):
        new_path = raw_path
    else:
        new_path = f"{raw_path}/videos" if raw_path else "/videos"
    return urlunparse((parsed.scheme, parsed.netloc, new_path, "", "", ""))


async def extract_batch_urls(
    url: str,
    *,
    limit: int = 0,
    options: YtDlpOptions | None = None,
    proxy: str = "",
    cookies_dir: Path = COOKIES_DIR,
    cookie_mode: str = "auto",
    pot_enabled: bool = True,
    pot_base_url: str = DEFAULT_POT_URL,
) -> list[tuple[str, str]]:
    """Extract (video_id_key, watch_url) pairs from a playlist or channel. limit=0 means unlimited."""
    opts = options or YtDlpOptions(
        proxy=proxy,
        cookies_dir=cookies_dir,
        cookie_mode=cookie_mode,
        pot_enabled=pot_enabled,
        pot_base_url=pot_base_url,
    )
    target_url = url.strip()
    kind = classify_url(target_url)
    if kind == "playlist":
        list_id = (parse_qs(urlparse(target_url).query).get("list") or [""])[0].strip()
        if list_id:
            target_url = f"https://www.youtube.com/playlist?list={list_id}"
    elif kind == "channel":
        target_url = _normalize_channel_url(target_url)

    args = [
        "--flat-playlist",
        "--dump-single-json",
        "--skip-download",
        "--extractor-args", "youtubetab:skip=authcheck",
    ]
    if limit and limit > 0:
        args.extend(["--playlist-end", str(limit)])

    cmd = build_ytdlp_cmd(*args, url=target_url, options=opts, purpose="batch")
    try:
        res = await run_command(cmd, env=build_proxy_env(opts.proxy), timeout=BATCH_TIMEOUT)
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
        if entry.get("_type") == "playlist":
            continue
        if entry.get("availability") in ("private", "needs_auth", "subscriber_only", "premium_only"):
            continue
        if entry.get("live_status") in ("is_live", "is_upcoming"):
            continue
        vid = _sanitize_id(str(entry.get("id") or ""))
        if vid == "unknown":
            continue
        title = str(entry.get("title") or "").strip()
        if vid == title or title in _UNAVAILABLE_ENTRY_TITLES:
            continue
        results.append((f"youtube:{vid}", f"https://www.youtube.com/watch?v={vid}"))

    if not results:
        raise RuntimeError("未从该链接中提取到可用视频")
    return results


async def _download_cover_only(
    url: str,
    *,
    video_id: str,
    downloads_dir: Path,
    opts: YtDlpOptions,
    cancel_check: Callable[[], bool] | None = None,
) -> bool:
    """Download only the thumbnail when a valid video already exists on disk."""
    cmd = build_ytdlp_cmd(
        "--no-playlist",
        "--skip-download",
        "--write-thumbnail",
        "--convert-thumbnails", "jpg",
        "-o", str(downloads_dir / f"{video_id}.%(ext)s"),
        url=url,
        options=opts,
        purpose="meta",
    )
    try:
        res = await run_command(
            cmd,
            env=build_proxy_env(opts.proxy),
            timeout=COVER_ONLY_TIMEOUT,
            cancel_check=cancel_check,
        )
    except CommandTimeoutError:
        return False
    return (not res.cancelled) and res.returncode == 0


async def _extract_cover_from_video(
    video_path: Path,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> Path | None:
    """Fallback: extract a JPEG frame from the downloaded video via ffmpeg when thumbnail download fails."""
    base_id = video_path.stem.split(".")[0]
    target = video_path.parent / f"{base_id}.jpg"
    ffmpeg = find_tool("ffmpeg")
    for seek_args in (["-ss", "00:00:01"], []):
        cmd = [
            ffmpeg,
            "-y",
            *seek_args,
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(target),
        ]
        try:
            res = await run_command(cmd, timeout=30, cancel_check=cancel_check)
        except (CommandTimeoutError, FileNotFoundError, OSError):
            return None
        if res.cancelled:
            return None
        if target.is_file() and target.stat().st_size > 0:
            return target
    return None


async def download_video(
    url: str,
    *,
    downloads_dir: Path = DOWNLOADS_DIR,
    options: YtDlpOptions | None = None,
    cookies_dir: Path = COOKIES_DIR,
    cookie_mode: str = "auto",
    pot_enabled: bool = True,
    pot_base_url: str = DEFAULT_POT_URL,
    proxy: str = "",
    timeout: int = 2700,
    cancel_check: Callable[[], bool] | None = None,
    on_progress: Callable[[int, str], object] | None = None,
) -> dict[str, Any]:
    opts = options or YtDlpOptions(
        proxy=proxy,
        cookies_dir=cookies_dir,
        cookie_mode=cookie_mode,
        pot_enabled=pot_enabled,
        pot_base_url=pot_base_url,
    )
    downloads_dir.mkdir(parents=True, exist_ok=True)
    video_id = extract_video_id(url)
    if video_id == "unknown":
        return {"ok": False, "error": f"无法从链接解析 YouTube 视频 ID: {url}"}

    existing = await asyncio.to_thread(find_existing_video, video_id, downloads_dir)
    if existing:
        if find_cover_for_video(existing):
            return {"ok": True, "video_path": str(existing), "video_id": video_id, "skipped": True}
        # Valid video already exists on disk; try fetching just the missing cover instead of re-downloading.
        if on_progress:
            await maybe_await(on_progress, 95, "检测到本地完整视频，正在补下封面...")
        await _download_cover_only(
            url,
            video_id=video_id,
            downloads_dir=downloads_dir,
            opts=opts,
            cancel_check=cancel_check,
        )
        if cancel_check and cancel_check():
            return {"ok": False, "cancelled": True, "error": "任务已取消"}
        if find_cover_for_video(existing):
            return {"ok": True, "video_path": str(existing), "video_id": video_id, "skipped": True}
        if await _extract_cover_from_video(existing, cancel_check=cancel_check):
            return {"ok": True, "video_path": str(existing), "video_id": video_id, "skipped": True}

    aria2c = find_tool("aria2c")
    has_aria2c = Path(aria2c).is_file()

    def _build_dl_cmd(run_opts: YtDlpOptions) -> list[str]:
        extra = [
            "--newline",
            "--continue",
            "--no-playlist",
            "-N", "4",
            "--http-chunk-size", "10M",
            "--retries", "10",
            "--fragment-retries", "10",
            "--retry-sleep", "exp=1:20",
            "--socket-timeout", "30",
            *_quality_args(run_opts.quality),
            "-o", str(downloads_dir / f"{video_id}.%(ext)s"),
            "--write-thumbnail",
            "--convert-thumbnails", "jpg",
        ]
        if has_aria2c:
            extra.extend([
                "--downloader", "aria2c",
                "--downloader-args", "aria2c:-x 8 -s 8 -k 1M --file-allocation=none --max-tries=10 --retry-wait=2 --summary-interval=2",
            ])
        return build_ytdlp_cmd(*extra, url=url, options=run_opts, purpose="download")

    async def _execute(run_opts: YtDlpOptions) -> tuple[dict[str, Any], bool]:
        cmd = _build_dl_cmd(run_opts)
        used_cookies = "--cookies" in cmd
        tracker = _DownloadProgressTracker()

        async def _on_line(line: str) -> None:
            if not on_progress:
                return
            parsed = tracker.feed(line)
            if parsed:
                pct, msg = parsed
                await maybe_await(on_progress, pct, msg)

        try:
            res = await run_command(
                cmd,
                env=_build_ytdlp_env(run_opts.proxy, aria2c if has_aria2c else ""),
                timeout=timeout,
                cancel_check=cancel_check,
                on_line=_on_line,
                stream="stdout",
            )
        except CommandTimeoutError:
            return {"ok": False, "error": f"下载超时（超过 {timeout // 60} 分钟）"}, used_cookies

        if res.cancelled:
            return {"ok": False, "cancelled": True, "error": "任务已取消"}, used_cookies

        if res.returncode != 0:
            err = _format_ytdlp_error(res.stderr, f"yt-dlp 下载失败 (code={res.returncode})")
            return {"ok": False, "error": err}, used_cookies

        final_video = await asyncio.to_thread(find_existing_video, video_id, downloads_dir)
        if not final_video:
            return {"ok": False, "error": "下载完成但未检测到包含视频轨的有效视频文件"}, used_cookies
        if not find_cover_for_video(final_video):
            await _extract_cover_from_video(final_video, cancel_check=cancel_check)
        if not find_cover_for_video(final_video):
            return {
                "ok": False,
                "error": f"下载完成但缺少有效封面文件（支持 {'/'.join(COVER_EXTS)}）",
            }, used_cookies

        return {"ok": True, "video_path": str(final_video), "video_id": video_id, "skipped": False}, used_cookies

    result, used_cookies = await _execute(opts)

    # Auto-heal corrupted .part / HTTP 416 resume errors by wiping partial remnants and retrying once.
    if not result.get("ok") and not result.get("cancelled") and _is_resume_corrupt_error(result.get("error", "")):
        removed = _remove_partial_remnants(video_id, downloads_dir, keep=existing)
        if removed:
            logger.warning("断点续传分片异常 (%s)，已清理残留 %s 并重新下载", result.get("error"), removed)
            result, used_cookies = await _execute(opts)

    # In auto mode with PO Token enabled, fall back to cookieless + PO Token if cookies were rotated/flagged.
    if (
        not result.get("ok")
        and not result.get("cancelled")
        and used_cookies
        and (opts.cookie_mode or "auto").strip().lower() == "auto"
        and opts.pot_enabled
        and _is_youtube_auth_or_bot_error(result.get("error", ""))
    ):
        logger.warning("下载携带 YouTube Cookies 触发验证/失效，自动降级为无 Cookie + PO Token 重试: %s", video_id)
        if on_progress:
            await maybe_await(on_progress, 0, "Cookies 触发验证，切换无 Cookie + PO Token 重试...")
        fallback_result, _ = await _execute(opts.without_cookies())
        if fallback_result.get("ok") or fallback_result.get("cancelled"):
            return fallback_result

    return result
