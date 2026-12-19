"""Bilibili video uploader with smart line probing, sliding-window chunking, and auto-failover."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from app.config import COOKIES_DIR, DEFAULT_FALLBACK_TID, UPLOAD_LINE_OPTIONS, validate_tid
from app.core.ai import filter_valid_tags
from app.core.bili_auth import bilibili_upload_network_guard, build_bilibili_credential
from app.core.cookies import cookie_path, parse_cookie_pairs
from app.core.utils import maybe_await
from app.core.ytdlp import VIDEO_EXTS, extract_video_id, find_cover_for_video

logger = logging.getLogger(__name__)

_DEFAULT_PROBE_VERSION = 20250923
_PROBE_URL = "https://member.bilibili.com/preupload?r=probe"
_PROBE_PAYLOAD_BYTES = 1024 * 1024  # 1 MiB real bandwidth test (avoids 0.1MB RTT-only trap)
_PROBE_API_TIMEOUT = 8.0
_PROBE_UPLOAD_TIMEOUT = 5.0
_PROBE_CACHE_TTL = 600.0  # 10 minutes
_CHUNK_UPLOAD_TIMEOUT = 90.0  # Per-request timeout (replaces 600s hang)
_PREUPLOAD_TIMEOUT = 30.0
_MAX_CHUNK_RETRIES = 3
_MAX_CONCURRENT_CHUNKS = 6
_SLOW_LINE_MIN_BPS = 350 * 1024  # 350 KB/s threshold for auto-failover when fallback lines exist
_SLOW_LINE_MIN_ELAPSED = 15.0
_FIRST_CHUNK_STALL_TIMEOUT = 30.0
_MAX_FAILOVER_LINES = 3

_DEAD_UPCDNS = frozenset({"qn", "ws", "kodo"})
_STANDARD_BILIVIDEO_UPCDNS = frozenset({"bda2", "bldsa", "tx", "qn", "ws"})

_BUILTIN_LINES: dict[str, dict[str, Any]] = {
    "bldsa": {
        "os": "upos",
        "upcdn": "bldsa",
        "probe_version": _DEFAULT_PROBE_VERSION,
        "zone": "cs",
        "probe_url": "//upos-cs-upcdnbldsa.bilivideo.com/OK",
    },
    "akbd": {
        "os": "upos",
        "upcdn": "akbd",
        "probe_version": _DEFAULT_PROBE_VERSION,
        "zone": "cs",
        "probe_url": "//bb27c891csbd.aikobo.cn/OK",
    },
    "estx": {
        "os": "upos",
        "upcdn": "estx",
        "probe_version": _DEFAULT_PROBE_VERSION,
        "zone": "cs",
        "probe_url": "//e17962d5cstx.esheep.com/OK",
    },
    "tx": {
        "os": "upos",
        "upcdn": "tx",
        "probe_version": _DEFAULT_PROBE_VERSION,
        "zone": "cs",
        "probe_url": "//upos-cs-upcdntx.bilivideo.com/OK",
    },
    "bda2": {
        "os": "upos",
        "upcdn": "bda2",
        "probe_version": _DEFAULT_PROBE_VERSION,
        "zone": "cs",
        "probe_url": "//upos-cs-upcdnbda2.bilivideo.com/OK",
    },
}

_DEFAULT_HEALTHY_ORDER = ("bldsa", "akbd", "estx", "tx")
_LINE_PROBE_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}

_AUTH_OR_RISK_KEYWORDS = (
    "未登录", "登录失效", "账号未登录", "sessdata", "bili_jct", "csrf",
    "风控", "验证码", "封禁", "权限不足", "禁止投稿", "实名认证",
)
_AUTH_OR_RISK_CODE_RE = re.compile(r"(?<!\d)(-101|-111|21001|21002|21015)(?!\d)")

_YOUTUBE_AUTH_OR_BOT_KEYWORDS = (
    "sign in to confirm you",
    "not a bot",
    "cookies are no longer valid",
    "use --cookies-from-browser or --cookies",
    "youtube 登录态失效",
)

_TRANSIENT_KEYWORDS = (
    "too many requests", "频率", "频繁", "timeout", "timed out",
    "could not resolve", "connection reset", "connection was reset",
    "recv failure", "ssl", "dns", "curl: (6)", "curl: (28)", "curl: (35)",
    "分片连续失败", "分片失败过多", "速度过慢", "首片响应过慢", "网络不稳定",
)
_TRANSIENT_CODE_RE = re.compile(r"(?<!\d)(429|502|503|504|21016|21017|21070)(?!\d)")

_AI_AUTH_OR_QUOTA_KEYWORDS = (
    "invalid_api_key",
    "incorrect api key",
    "invalid api key",
    "authentication_error",
    "authentication failed",
    "invalid x-api-key",
    "unauthorized",
    "insufficient_quota",
    "insufficient balance",
    "insufficient_balance",
    "exceeded your current quota",
    "billing",
    "余额不足",
    "额度不足",
    "欠费",
    "api key 无效",
    "密钥无效",
    "鉴权失败",
    "权限不足",
    "无权访问该模型",
    "的 api key",
    "请填写完整的 api base url",
)
_AI_AUTH_OR_QUOTA_CODE_RE = re.compile(r"(?<!\d)(401|402|403)(?!\d)")


class _LineFailoverError(RuntimeError):
    """Raised when the active CDN line is stalling or failing and should switch to a fallback line."""


def classify_error(error_msg: str, *, stage: str | None = None) -> str:
    """Classify errors into 'fatal_yt_auth', 'fatal_auth', 'fatal_ai_auth', 'transient', or 'fatal'."""
    low = (error_msg or "").lower()
    if stage == "ai":
        if any(kw in low for kw in _AI_AUTH_OR_QUOTA_KEYWORDS) or _AI_AUTH_OR_QUOTA_CODE_RE.search(low):
            return "fatal_ai_auth"
        if any(kw in low for kw in _TRANSIENT_KEYWORDS) or _TRANSIENT_CODE_RE.search(low):
            return "transient"
        return "fatal"

    if stage in ("extract", "download"):
        if any(kw in low for kw in _YOUTUBE_AUTH_OR_BOT_KEYWORDS):
            return "fatal_yt_auth"
        if any(kw in low for kw in _TRANSIENT_KEYWORDS) or _TRANSIENT_CODE_RE.search(low):
            return "transient"
        return "fatal"

    if stage == "upload":
        if any(kw in low for kw in _AUTH_OR_RISK_KEYWORDS) or _AUTH_OR_RISK_CODE_RE.search(low):
            return "fatal_auth"
        if any(kw in low for kw in _TRANSIENT_KEYWORDS) or _TRANSIENT_CODE_RE.search(low):
            return "transient"
        return "fatal"

    if any(kw in low for kw in _YOUTUBE_AUTH_OR_BOT_KEYWORDS):
        return "fatal_yt_auth"
    if any(kw in low for kw in _AUTH_OR_RISK_KEYWORDS) or _AUTH_OR_RISK_CODE_RE.search(low):
        return "fatal_auth"
    if any(kw in low for kw in _TRANSIENT_KEYWORDS) or _TRANSIENT_CODE_RE.search(low):
        return "transient"
    return "fatal"


def _normalize_source_url(source_url: str) -> str:
    """Keep repost source URL within Bilibili's 200-char limit."""
    raw = (source_url or "").strip()
    if len(raw) <= 200:
        return raw
    vid = extract_video_id(raw)
    if vid != "unknown":
        return f"https://www.youtube.com/watch?v={vid}"
    return raw[:200]


def _format_speed(bps: float) -> str:
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.1f} MB/s"
    if bps >= 1024:
        return f"{bps / 1024:.0f} KB/s"
    return ""


def _read_file_chunk(path: str, offset: int, size: int) -> bytes:
    with open(path, "rb") as fh:
        fh.seek(offset)
        return fh.read(size)


def _read_handle_chunk(fh: Any, lock: threading.Lock, offset: int, size: int) -> bytes:
    """Thread-safe chunk read on a single shared file handle (avoids per-chunk open/close & AV rescans)."""
    with lock:
        fh.seek(offset)
        return fh.read(size)


def _build_credential(cookies_file: Path):
    return build_bilibili_credential(parse_cookie_pairs(cookies_file))


def parse_probe_lines(probe_data: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Parse Bilibili preupload?r=probe payload into normalized UPOS line descriptors."""
    raw_lines = (probe_data or {}).get("lines")
    parsed: list[dict[str, Any]] = []
    seen: set[str] = set()

    if isinstance(raw_lines, list):
        for item in raw_lines:
            if not isinstance(item, dict):
                continue
            os_name = str(item.get("os") or "upos").strip().lower()
            if os_name != "upos":
                continue
            probe_url = str(item.get("probe_url") or "").strip()
            query = str(item.get("query") or "").strip()
            qs = parse_qs(query)
            upcdn = (qs.get("upcdn") or [str(item.get("upcdn") or "")])[0].strip().lower()
            if not upcdn or not probe_url or upcdn in _DEAD_UPCDNS or upcdn in seen:
                continue
            raw_ver = (qs.get("probe_version") or [str(item.get("probe_version") or _DEFAULT_PROBE_VERSION)])[0]
            try:
                probe_version = int(raw_ver)
            except (TypeError, ValueError):
                probe_version = _DEFAULT_PROBE_VERSION
            zone = (qs.get("zone") or [""])[0].strip()
            seen.add(upcdn)
            parsed.append({
                "os": "upos",
                "upcdn": upcdn,
                "probe_version": probe_version,
                "zone": zone,
                "query": query,
                "probe_url": probe_url,
            })

    if not parsed:
        return [dict(_BUILTIN_LINES[name]) for name in _DEFAULT_HEALTHY_ORDER]
    return parsed


def demote_upload_line(proxy: str, upcdn: str) -> None:
    """Move a slow or failing CDN line to the back of the cached probe order."""
    key = proxy or ""
    cached = _LINE_PROBE_CACHE.get(key)
    if not cached:
        return
    ts, lines = cached
    target = (upcdn or "").strip().lower()
    reordered = [line for line in lines if line.get("upcdn") != target]
    demoted = [line for line in lines if line.get("upcdn") == target]
    if demoted:
        _LINE_PROBE_CACHE[key] = (ts, reordered + demoted)


def clear_line_probe_cache() -> None:
    _LINE_PROBE_CACHE.clear()


async def probe_upload_lines(
    *,
    proxy: str = "",
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    """Fetch Bilibili's live UPOS lines and rank them concurrently using a 1 MiB throughput test."""
    from bilibili_api.utils.network import get_client

    cache_key = proxy or ""
    now = time.monotonic()
    cached = _LINE_PROBE_CACHE.get(cache_key)
    if not force_refresh and cached and (now - cached[0]) < _PROBE_CACHE_TTL and cached[1]:
        return [dict(item) for item in cached[1]]

    client = get_client()
    candidates: list[dict[str, Any]] = []
    try:
        resp = await asyncio.wait_for(
            client.request(
                method="GET",
                url=_PROBE_URL,
                headers={"Referer": "https://member.bilibili.com/"},
            ),
            timeout=_PROBE_API_TIMEOUT,
        )
        if resp.code < 400:
            candidates = parse_probe_lines(resp.json())
    except Exception as exc:
        logger.debug("拉取 B 站实时线路列表失败，降级内置线路: %s", exc)

    if not candidates:
        candidates = [dict(_BUILTIN_LINES[name]) for name in _DEFAULT_HEALTHY_ORDER]

    payload = bytes(_PROBE_PAYLOAD_BYTES)

    async def _measure_one(line: dict[str, Any]) -> tuple[dict[str, Any], float | None]:
        probe_url = str(line.get("probe_url") or "")
        url = f"https:{probe_url}" if probe_url.startswith("//") else probe_url
        start = time.perf_counter()
        try:
            res = await asyncio.wait_for(
                client.request(method="POST", url=url, data=payload),
                timeout=_PROBE_UPLOAD_TIMEOUT,
            )
            elapsed = max(0.001, time.perf_counter() - start)
            if res.code < 400:
                return line, _PROBE_PAYLOAD_BYTES / elapsed
        except Exception as exc:
            logger.debug("线路 %s 测速失败/超时: %s", line.get("upcdn"), exc)
        return line, None

    results = await asyncio.gather(*(_measure_one(line) for line in candidates))
    succeeded = [(line, bps) for line, bps in results if bps is not None]
    succeeded.sort(key=lambda item: item[1], reverse=True)

    if succeeded:
        ranked = [dict(line) for line, _ in succeeded]
        summary = ", ".join(
            f"{line['upcdn']}({_format_speed(bps)})" for line, bps in succeeded
        )
        logger.info("B 站上传线路测速完成: %s", summary)
        _LINE_PROBE_CACHE[cache_key] = (time.monotonic(), ranked)
    else:
        # Fallback to known healthy order (excluding bda2 unless nothing else exists).
        ranked = [line for line in candidates if line.get("upcdn") != "bda2"]
        if not ranked:
            ranked = [dict(_BUILTIN_LINES[name]) for name in _DEFAULT_HEALTHY_ORDER]
        logger.warning("B 站测速全部超时，使用默认高速备选线路: %s", [l["upcdn"] for l in ranked])
        # Keep only a short 30s TTL on unprobed fallback so transient outages do not poison 10 minutes.
        _LINE_PROBE_CACHE[cache_key] = (time.monotonic() - _PROBE_CACHE_TTL + 30.0, ranked)
    return [dict(item) for item in ranked]


def _resolve_explicit_line(upload_line: str) -> dict[str, Any] | None:
    key = (upload_line or "auto").strip().lower()
    if key == "auto" or key not in UPLOAD_LINE_OPTIONS:
        return None
    base = _BUILTIN_LINES.get(key)
    return dict(base) if base else None


def _build_fast_uploader(
    *,
    base_cls: type,
    pages: list[Any],
    meta: Any,
    credential: Any,
    line_info: dict[str, Any],
    chunk_timeout: float = _CHUNK_UPLOAD_TIMEOUT,
    allow_slow_failover: bool = False,
    min_speed_bps: float = _SLOW_LINE_MIN_BPS,
    max_chunk_retries: int = _MAX_CHUNK_RETRIES,
    cancel_check: Callable[[], bool] | None = None,
):
    """Create a VideoUploader subclass with sliding-window chunking, per-chunk timeouts, and slow-line detection."""
    from bilibili_api.exceptions.ApiException import ApiException
    from bilibili_api.exceptions.NetworkException import NetworkException
    from bilibili_api.utils.network import get_client
    from bilibili_api.video_uploader import VideoUploaderEvents, _API

    class _FastVideoUploader(base_cls):  # type: ignore[valid-type, misc]
        def __init__(self) -> None:
            super().__init__(pages, meta, credential)
            self._line_info = dict(line_info)
            self.line = dict(line_info)
            self._chunk_timeout = float(chunk_timeout)
            self._allow_slow_failover = bool(allow_slow_failover)
            self._min_speed_bps = float(min_speed_bps)
            self._max_chunk_retries = max(0, int(max_chunk_retries))
            self._cancel_check = cancel_check
            self._fast_task: asyncio.Task | None = None
            self._aborted = False

        @staticmethod
        def _switch_upload_endpoint(preupload: dict, line: dict | None = None) -> dict:
            if (
                line is not None
                and line.get("upcdn") in _STANDARD_BILIVIDEO_UPCDNS
                and re.match(r"//upos-(sz|cs)-upcdn(bda2|ws|qn)\.bilivideo\.com", str(preupload.get("endpoint") or ""))
            ):
                preupload["endpoint"] = re.sub(
                    r"upcdn(bda2|qn|ws)", f"upcdn{line['upcdn']}", preupload["endpoint"]
                )
            return preupload

        async def _preupload(self, page) -> dict:
            self.dispatch(VideoUploaderEvents.PREUPLOAD.value, {"page": page})
            api = _API["preupload"]
            session = get_client()

            if page.cached_size is None:
                page.cached_size = os.path.getsize(page.path)

            params: dict[str, Any] = {
                "profile": "ugcfx/bup",
                "name": os.path.basename(page.path),
                "size": page.get_size(),
                "r": self.line["os"],
                "ssl": "0",
                "version": "2.14.0",
                "build": "2100400",
                "upcdn": self.line["upcdn"],
                "probe_version": str(self.line["probe_version"]),
            }
            if self.line.get("zone"):
                params["zone"] = self.line["zone"]

            resp = await asyncio.wait_for(
                session.request(
                    method="GET",
                    url=api["url"],
                    params=params,
                    cookies=await self.credential.get_buvid_cookies(),
                    headers={
                        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
                        "Referer": "https://www.bilibili.com",
                    },
                ),
                timeout=min(_PREUPLOAD_TIMEOUT, self._chunk_timeout),
            )
            if resp.code >= 400:
                self.dispatch(VideoUploaderEvents.PREUPLOAD_FAILED.value, {"page": page})
                raise NetworkException(resp.code, "")

            preupload = resp.json()
            if preupload.get("OK") != 1:
                self.dispatch(VideoUploaderEvents.PREUPLOAD_FAILED.value, {"page": page})
                raise ApiException(json.dumps(preupload))

            preupload = self._switch_upload_endpoint(preupload, self.line)
            url = self._get_upload_url(preupload)

            resp2 = await asyncio.wait_for(
                session.request(
                    method="POST",
                    url=url,
                    headers={
                        "x-upos-auth": preupload["auth"],
                        "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
                        "referer": "https://www.bilibili.com",
                    },
                    params={
                        "uploads": "",
                        "output": "json",
                        "profile": "ugcfx/bup",
                        "filesize": page.get_size(),
                        "partsize": preupload["chunk_size"],
                        "biz_id": preupload["biz_id"],
                    },
                ),
                timeout=min(_PREUPLOAD_TIMEOUT, self._chunk_timeout),
            )
            if resp2.code >= 400:
                self.dispatch(VideoUploaderEvents.PREUPLOAD_FAILED.value, {"page": page})
                raise ApiException("获取 upload_id 错误")

            data = resp2.json()
            if data.get("OK") != 1:
                self.dispatch(VideoUploaderEvents.PREUPLOAD_FAILED.value, {"page": page})
                raise ApiException("获取 upload_id 错误：" + json.dumps(data))

            preupload["upload_id"] = data["upload_id"]
            return preupload

        async def _upload_page(self, page) -> dict:
            preupload = await self._preupload(page)
            self.dispatch(VideoUploaderEvents.PRE_PAGE.value, {"page": page})

            page_size = page.get_size()
            chunk_size = max(1, int(preupload["chunk_size"]))
            offsets = list(range(0, page_size, chunk_size))
            total_chunks = len(offsets)
            upload_id = str(preupload["upload_id"])
            upcdn = str(self.line.get("upcdn") or "upos")
            url = self._get_upload_url(preupload)
            session = get_client()

            worker_count = max(1, min(_MAX_CONCURRENT_CHUNKS, int(preupload.get("threads") or 3), total_chunks))
            queue: asyncio.Queue[tuple[int, int, int]] = asyncio.Queue()
            for idx, offset in enumerate(offsets):
                queue.put_nowait((idx, offset, 0))

            completed_chunks: set[int] = set()
            bytes_uploaded = 0
            consecutive_fails = 0
            total_fails = 0
            started_at = time.monotonic()
            fatal_err: list[BaseException] = []
            stop_workers = asyncio.Event()
            fail_limit = max(6, total_chunks // 2)
            file_lock = threading.Lock()
            shared_fh = open(page.path, "rb")

            def _current_speed_bps() -> float:
                elapsed = time.monotonic() - started_at
                if elapsed <= 0.05 or bytes_uploaded <= 0:
                    return 0.0
                return bytes_uploaded / elapsed

            async def _worker() -> None:
                nonlocal bytes_uploaded, consecutive_fails, total_fails
                while not stop_workers.is_set():
                    if self._aborted or (self._cancel_check and self._cancel_check()):
                        stop_workers.set()
                        return
                    try:
                        chunk_number, offset, attempt = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return

                    chunk_bytes = await asyncio.to_thread(
                        _read_handle_chunk, shared_fh, file_lock, offset, chunk_size
                    )
                    real_size = len(chunk_bytes)
                    cb_data = {
                        "page": page,
                        "offset": offset,
                        "chunk_number": chunk_number,
                        "total_chunk_count": total_chunks,
                        "completed_chunks": len(completed_chunks),
                        "speed_bps": _current_speed_bps(),
                        "upcdn": upcdn,
                    }
                    self.dispatch(VideoUploaderEvents.PRE_CHUNK.value, dict(cb_data))

                    params = {
                        "partNumber": str(chunk_number + 1),
                        "uploadId": upload_id,
                        "chunk": str(chunk_number),
                        "chunks": str(total_chunks),
                        "size": str(real_size),
                        "start": str(offset),
                        "end": str(offset + real_size),
                        "total": str(page_size),
                    }

                    err_info = ""
                    try:
                        resp = await asyncio.wait_for(
                            session.request(
                                method="PUT",
                                url=url,
                                data=chunk_bytes,  # type: ignore[arg-type]
                                params=params,
                                headers={"x-upos-auth": preupload["auth"]},
                            ),
                            timeout=self._chunk_timeout,
                        )
                        if resp.code >= 400:
                            err_info = f"Status {resp.code}"
                        else:
                            text = resp.utf8_text()
                            if text != "MULTIPART_PUT_SUCCESS" and text != "":
                                err_info = f"分块上传响应异常: {text[:80]}"
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        err_info = str(exc) or type(exc).__name__

                    if err_info:
                        consecutive_fails += 1
                        total_fails += 1
                        fail_cb = dict(cb_data)
                        fail_cb["info"] = err_info
                        self.dispatch(VideoUploaderEvents.CHUNK_FAILED.value, fail_cb)

                        if self._aborted or (self._cancel_check and self._cancel_check()):
                            stop_workers.set()
                            return

                        if attempt >= self._max_chunk_retries or consecutive_fails >= 4 or total_fails >= fail_limit:
                            fatal_err.append(
                                _LineFailoverError(
                                    f"线路 {upcdn} 分片失败过多（连续 {consecutive_fails} 次，累计 {total_fails} 次）：{err_info}"
                                )
                            )
                            stop_workers.set()
                            return

                        queue.put_nowait((chunk_number, offset, attempt + 1))
                        await asyncio.sleep(min(2.0, 0.5 * (attempt + 1)))
                        continue

                    # Chunk succeeded
                    consecutive_fails = 0
                    if chunk_number not in completed_chunks:
                        completed_chunks.add(chunk_number)
                        bytes_uploaded += real_size
                    speed_bps = _current_speed_bps()
                    done_cb = dict(cb_data)
                    done_cb["completed_chunks"] = len(completed_chunks)
                    done_cb["speed_bps"] = speed_bps
                    self.dispatch(VideoUploaderEvents.AFTER_CHUNK.value, done_cb)

                    # Slow-line check (only when a fallback line is available and remaining work is non-trivial)
                    if self._allow_slow_failover and len(completed_chunks) < total_chunks:
                        elapsed = time.monotonic() - started_at
                        if elapsed >= _SLOW_LINE_MIN_ELAPSED and speed_bps < self._min_speed_bps:
                            fatal_err.append(
                                _LineFailoverError(
                                    f"线路 {upcdn} 速度过慢（{_format_speed(speed_bps)} < {_format_speed(self._min_speed_bps)}）"
                                )
                            )
                            stop_workers.set()
                            return

            async def _stall_watchdog() -> None:
                if not self._allow_slow_failover:
                    return
                while not stop_workers.is_set():
                    await asyncio.sleep(2.0)
                    if stop_workers.is_set() or self._aborted:
                        return
                    elapsed = time.monotonic() - started_at
                    if not completed_chunks and elapsed >= _FIRST_CHUNK_STALL_TIMEOUT:
                        fatal_err.append(
                            _LineFailoverError(f"线路 {upcdn} 首片响应过慢（{elapsed:.0f}s 无分片完成）")
                        )
                        stop_workers.set()
                        return

            workers = [asyncio.create_task(_worker()) for _ in range(worker_count)]
            watchdog = asyncio.create_task(_stall_watchdog())
            try:
                while any(not w.done() for w in workers):
                    if stop_workers.is_set():
                        for w in workers:
                            if not w.done():
                                w.cancel()
                        break
                    await asyncio.sleep(0.15)
                await asyncio.gather(*workers, return_exceptions=True)
            finally:
                stop_workers.set()
                watchdog.cancel()
                try:
                    await watchdog
                except asyncio.CancelledError:
                    pass
                try:
                    shared_fh.close()
                except OSError:
                    pass

            if fatal_err:
                raise fatal_err[0]
            if self._aborted or (self._cancel_check and self._cancel_check()):
                raise asyncio.CancelledError("用户手动取消")
            if len(completed_chunks) < total_chunks:
                raise _LineFailoverError(f"线路 {upcdn} 分片未完整上传 ({len(completed_chunks)}/{total_chunks})")

            data = await asyncio.wait_for(
                self._complete_page(page, total_chunks, preupload, upload_id),
                timeout=self._chunk_timeout,
            )
            self.dispatch(VideoUploaderEvents.AFTER_PAGE.value, {"page": page})
            return data

        async def start(self) -> dict:  # type: ignore[override]
            self.line = dict(self._line_info)
            task = asyncio.create_task(self._main())
            self._fast_task = task
            try:
                result = await task
                self._fast_task = None
                return result
            except asyncio.CancelledError:
                return {}
            except Exception as exc:
                self.dispatch(VideoUploaderEvents.FAILED.value, {"err": exc})
                raise

        async def abort(self) -> None:
            self._aborted = True
            if self._fast_task and not self._fast_task.done():
                self._fast_task.cancel("用户手动取消")
            self.dispatch(VideoUploaderEvents.ABORTED.value, None)

    return _FastVideoUploader()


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
    upload_line: str = "auto",
    cancel_check: Callable[[], bool] | None = None,
    on_progress: Callable[[int, str], object] | None = None,
) -> dict[str, Any]:
    """Upload a single repost (copyright=2) video to Bilibili with smart CDN probing and failover."""
    from bilibili_api.video_uploader import VideoMeta, VideoUploader, VideoUploaderEvents, VideoUploaderPage

    if cancel_check and cancel_check():
        return {"ok": False, "cancelled": True, "error": "任务已手动取消"}

    cookies_file = cookie_path("bilibili", cookies_dir)
    if not cookies_file.exists():
        return {"ok": False, "error": "未找到 B 站 Cookies 文件（未登录）", "error_kind": "fatal_auth"}

    vpath = Path(video_path)
    if not vpath.is_file() or vpath.suffix.lower() not in VIDEO_EXTS:
        return {"ok": False, "error": f"视频文件无效或不存在: {video_path}", "error_kind": "fatal"}

    cover = find_cover_for_video(vpath)
    if not cover:
        return {"ok": False, "error": f"未找到封面文件（同目录缺少 {vpath.stem.split('.')[0]}.webp/.jpg）", "error_kind": "fatal"}

    try:
        credential = _build_credential(cookies_file)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "error_kind": "fatal_auth"}

    safe_title = (title or "未命名视频")[:80]
    safe_desc = (description or "")[:2000]
    safe_tags = filter_valid_tags(tags)
    safe_tid = validate_tid(tid, DEFAULT_FALLBACK_TID)

    meta = VideoMeta(
        tid=safe_tid,
        title=safe_title,
        desc=safe_desc,
        tags=safe_tags,
        original=False,
        source=_normalize_source_url(source_url),
        cover=str(cover),
    )

    use_fast_uploader = getattr(VideoUploader, "__module__", "").startswith("bilibili_api")
    user_cancelled = False
    active_uploader: list[Any] = [None]

    async def _abort_active() -> None:
        up = active_uploader[0]
        if up is None:
            return
        try:
            await up.abort()
        except Exception as exc:
            logger.debug("中止上传时忽略异常: %s", exc)

    async def _report(pct: int, msg: str) -> None:
        if not on_progress:
            return
        try:
            await maybe_await(on_progress, pct, msg)
        except Exception as exc:
            logger.debug("上传进度回调异常: %s", exc)

    async def _watch_cancel() -> None:
        nonlocal user_cancelled
        if not cancel_check:
            return
        while not user_cancelled:
            await asyncio.sleep(0.4)
            if cancel_check():
                user_cancelled = True
                await _abort_active()
                return

    watcher = asyncio.create_task(_watch_cancel()) if cancel_check else None
    try:
        with bilibili_upload_network_guard(proxy=proxy, timeout=_CHUNK_UPLOAD_TIMEOUT):
            if use_fast_uploader:
                explicit = _resolve_explicit_line(upload_line)
                if explicit is not None:
                    candidate_lines = [explicit]
                else:
                    await _report(0, "正在测速优选 B 站上传线路...")
                    probed = await probe_upload_lines(proxy=proxy)
                    candidate_lines = probed[:_MAX_FAILOVER_LINES]
            else:
                # Preserve exact behavior when VideoUploader is monkeypatched in unit tests.
                candidate_lines = [dict(_BUILTIN_LINES["bldsa"])]

            last_error = ""
            for idx, line_info in enumerate(candidate_lines):
                if user_cancelled or (cancel_check and cancel_check()):
                    return {"ok": False, "cancelled": True, "error": "任务已手动取消"}

                upcdn = str(line_info.get("upcdn") or "upos")
                has_fallback = use_fast_uploader and (idx + 1 < len(candidate_lines))
                page = VideoUploaderPage(path=str(vpath.resolve()), title=safe_title, description=safe_desc)
                page.cached_size = vpath.stat().st_size

                if use_fast_uploader:
                    uploader = _build_fast_uploader(
                        base_cls=VideoUploader,
                        pages=[page],
                        meta=meta,
                        credential=credential,
                        line_info=line_info,
                        chunk_timeout=_CHUNK_UPLOAD_TIMEOUT,
                        allow_slow_failover=has_fallback,
                        cancel_check=cancel_check,
                    )
                else:
                    uploader = VideoUploader([page], meta, credential)

                active_uploader[0] = uploader
                chunk_fails = 0
                chunk_aborted = False
                max_pct = 0
                entered_submit = False

                @uploader.on("__ALL__")
                async def _on_event(data: dict[str, Any]) -> None:
                    nonlocal chunk_fails, chunk_aborted, user_cancelled, max_pct, entered_submit
                    if cancel_check and cancel_check() and not user_cancelled:
                        user_cancelled = True
                        await _abort_active()
                        return

                    # bilibili-api-python dispatches __ALL__ as {"name": EVENT_NAME, "data": (payload_dict, ...)}
                    ev_name = str(data.get("name") or data.get("event") or "").upper()
                    raw_args = data.get("data")
                    payload = (
                        raw_args[0]
                        if isinstance(raw_args, (list, tuple)) and raw_args and isinstance(raw_args[0], dict)
                        else data
                    )

                    if ev_name == VideoUploaderEvents.CHUNK_FAILED.value:
                        chunk_fails += 1
                        if chunk_fails >= 5 and not chunk_aborted:
                            chunk_aborted = True
                            await _abort_active()
                        return

                    if ev_name == VideoUploaderEvents.AFTER_CHUNK.value:
                        chunk_fails = 0
                        if "completed_chunks" in payload:
                            done = int(payload.get("completed_chunks") or 0)
                            total = max(1, int(payload.get("total_chunk_count") or 1))
                            pct = min(98, max(max_pct, int((done / total) * 100)))
                            max_pct = pct
                            spd = _format_speed(float(payload.get("speed_bps") or 0.0))
                            line_tag = str(payload.get("upcdn") or upcdn)
                            detail = f" · {spd} ({line_tag})" if spd else f" ({line_tag})"
                            await _report(pct, f"正在上传分片 {pct}%{detail}")
                        return

                    if ev_name == VideoUploaderEvents.PRE_CHUNK.value:
                        if chunk_aborted or user_cancelled:
                            await _abort_active()
                            return
                        total = max(1, int(payload.get("total_chunk_count", payload.get("total_chunks", 1)) or 1))
                        if "completed_chunks" in payload:
                            done = int(payload.get("completed_chunks") or 0)
                            pct = min(98, max(max_pct, int((done / total) * 100)))
                            max_pct = pct
                            spd = _format_speed(float(payload.get("speed_bps") or 0.0))
                            line_tag = str(payload.get("upcdn") or upcdn)
                            detail = f" · {spd} ({line_tag})" if spd else f" ({line_tag})"
                            await _report(pct, f"正在上传分片 {pct}%{detail}")
                        else:
                            chunk_idx = payload.get("chunk_number", payload.get("chunk_idx", 0))
                            pct = min(98, max(0, int((int(chunk_idx or 0) / total) * 100)))
                            await _report(pct, f"正在上传分片 {pct}%")
                    elif ev_name == VideoUploaderEvents.PRE_COVER.value:
                        await _report(99, "正在上传封面...")
                    elif ev_name == VideoUploaderEvents.PRE_SUBMIT.value:
                        entered_submit = True
                        if cancel_check and cancel_check():
                            user_cancelled = True
                            await _abort_active()
                            return
                        await _report(99, "正在提交稿件...")

                if idx == 0:
                    start_msg = f"开始上传到 B 站（线路 {upcdn}）..." if use_fast_uploader else "开始上传到 B 站..."
                    await _report(0, start_msg)

                try:
                    res = await uploader.start()
                except asyncio.CancelledError:
                    if user_cancelled or (cancel_check and cancel_check()):
                        return {"ok": False, "cancelled": True, "error": "任务已手动取消"}
                    await _abort_active()
                    raise
                except Exception as exc:
                    if user_cancelled or (cancel_check and cancel_check()):
                        return {"ok": False, "cancelled": True, "error": "任务已手动取消"}
                    err = str(exc) or type(exc).__name__
                    last_error = err
                    kind = classify_error(err, stage="upload")
                    if entered_submit and kind == "transient":
                        return {
                            "ok": False,
                            "error": (
                                f"稿件提交阶段网络异常（{err}），B 站可能已接收投稿，"
                                "为防重复投稿已停止自动重试，请先前往 B 站创作中心确认后再决定是否重试"
                            ),
                            "error_kind": "uncertain_submit",
                            "uncertain_submit": True,
                        }
                    if has_fallback and not entered_submit and (isinstance(exc, _LineFailoverError) or kind == "transient"):
                        next_upcdn = str(candidate_lines[idx + 1].get("upcdn") or "备用线路")
                        demote_upload_line(proxy, upcdn)
                        logger.warning("B 站上传线路 %s 异常/过慢，自动切换至 %s: %s", upcdn, next_upcdn, err)
                        await _report(0, f"线路 {upcdn} 较慢或异常，正在切换至 {next_upcdn}...")
                        continue
                    return {"ok": False, "error": err, "error_kind": kind}

                bvid = str((res or {}).get("bvid") or "")
                aid = str((res or {}).get("aid") or "")
                # If Bilibili already accepted the submission and returned a bvid, always record success.
                if bvid:
                    await _report(100, f"上传成功 {bvid}")
                    return {"ok": True, "bvid": bvid, "aid": aid}
                if user_cancelled or (cancel_check and cancel_check()):
                    return {"ok": False, "cancelled": True, "error": "任务已手动取消"}
                if chunk_aborted:
                    err = f"分片连续失败 {chunk_fails} 次，网络不稳定"
                    if has_fallback and not entered_submit:
                        next_upcdn = str(candidate_lines[idx + 1].get("upcdn") or "备用线路")
                        demote_upload_line(proxy, upcdn)
                        logger.warning("B 站上传线路 %s 分片连续失败，自动切换至 %s", upcdn, next_upcdn)
                        await _report(0, f"线路 {upcdn} 不稳定，正在切换至 {next_upcdn}...")
                        last_error = err
                        continue
                    raise RuntimeError(err)
                await _report(100, "上传成功")
                return {"ok": True, "bvid": bvid, "aid": aid}

            return {
                "ok": False,
                "error": last_error or "所有 B 站上传线路均失败",
                "error_kind": classify_error(last_error or "网络不稳定"),
            }
    except asyncio.CancelledError:
        await _abort_active()
        raise
    except Exception as exc:
        if user_cancelled or (cancel_check and cancel_check()):
            return {"ok": False, "cancelled": True, "error": "任务已手动取消"}
        err = str(exc) or type(exc).__name__
        return {"ok": False, "error": err, "error_kind": classify_error(err)}
    finally:
        if watcher is not None:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass
