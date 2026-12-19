"""Cached thumbnail proxy with shared httpx connection pool, disk/memory cache, and singleflight dedup."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import hashlib
import logging
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

logger = logging.getLogger(__name__)

ALLOWED_IMAGE_HOSTS = frozenset({"i.ytimg.com", "i9.ytimg.com", "img.youtube.com", "yt3.ggpht.com"})
MAX_PROXY_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MiB

_MEM_MAX_ITEMS = 128
_MEM_MAX_BYTES = 16 * 1024 * 1024  # 16 MiB
_DISK_MAX_FILES = 1200
_NEGATIVE_TTL_SEC = 15.0
_MAX_UPSTREAM_CONCURRENCY = 6

# Matches standard YouTube video thumbnail paths like:
#   /vi/<video_id>/maxresdefault.jpg
#   /vi_webp/<video_id>/maxresdefault.webp
_YT_HIGHRES_THUMB_RE = re.compile(
    r"^/(vi(?:_webp)?)/([A-Za-z0-9_-]{6,20})/(maxresdefault|sddefault|hqdefault|hq720)\.(jpg|jpeg|webp)$",
    re.IGNORECASE,
)

_EXT_TO_CTYPE = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".png": "image/png",
    ".gif": "image/gif",
}
_CTYPE_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/png": ".png",
    "image/gif": ".gif",
}


class ThumbnailProxyError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def validate_image_url(raw_url: str) -> str:
    cleaned = (raw_url or "").strip()
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() not in ("http", "https") or host not in ALLOWED_IMAGE_HOSTS:
        raise ThumbnailProxyError(400, "仅允许代理 YouTube 封面域名图片")
    return cleaned


def build_candidate_urls(raw_url: str, size: str = "thumb") -> list[str]:
    """Return ordered candidate URLs; for 'thumb' size, prefer lightweight mqdefault before original."""
    cleaned = validate_image_url(raw_url)
    if (size or "thumb").strip().lower() != "thumb":
        return [cleaned]

    parsed = urlparse(cleaned)
    m = _YT_HIGHRES_THUMB_RE.match(parsed.path or "")
    if not m:
        return [cleaned]

    kind, vid, _variant, ext = m.groups()
    ext_low = ext.lower()
    host = parsed.netloc
    scheme = parsed.scheme
    candidates: list[str] = []
    if kind.lower() == "vi_webp" or ext_low == "webp":
        candidates.append(f"{scheme}://{host}/vi_webp/{vid}/mqdefault.webp")
    candidates.append(f"{scheme}://{host}/vi/{vid}/mqdefault.jpg")
    candidates.append(cleaned)
    # Preserve order while deduplicating
    return list(dict.fromkeys(candidates))


class ThumbnailProxyCache:
    """Two-level (memory LRU + disk) thumbnail proxy cache with shared httpx pools and singleflight."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self._mem: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._mem_bytes = 0
        self._neg_cache: dict[str, tuple[float, int, str]] = {}
        self._inflight: dict[str, asyncio.Future[tuple[bytes, str]]] = {}
        self._clients: dict[str, httpx.AsyncClient] = {}
        self._sem = asyncio.Semaphore(_MAX_UPSTREAM_CONCURRENCY)
        self._disk_writes_since_prune = 0

    def _cache_key(self, url: str, size: str) -> str:
        norm_size = "full" if (size or "").strip().lower() == "full" else "thumb"
        return hashlib.sha256(f"{norm_size}:{url}".encode("utf-8")).hexdigest()[:32]

    def _mem_get(self, key: str) -> tuple[bytes, str] | None:
        hit = self._mem.get(key)
        if hit is not None:
            self._mem.move_to_end(key)
        return hit

    def _mem_put(self, key: str, data: bytes, ctype: str) -> None:
        if len(data) > _MEM_MAX_BYTES // 2:
            return
        old = self._mem.pop(key, None)
        if old is not None:
            self._mem_bytes -= len(old[0])
        self._mem[key] = (data, ctype)
        self._mem_bytes += len(data)
        while len(self._mem) > _MEM_MAX_ITEMS or self._mem_bytes > _MEM_MAX_BYTES:
            _, (evicted, _) = self._mem.popitem(last=False)
            self._mem_bytes -= len(evicted)

    def _disk_read(self, key: str) -> tuple[bytes, str] | None:
        if not self.cache_dir.is_dir():
            return None
        for ext, ctype in _EXT_TO_CTYPE.items():
            fp = self.cache_dir / f"{key}{ext}"
            if fp.is_file():
                try:
                    data = fp.read_bytes()
                    if data:
                        return data, ctype
                except OSError:
                    return None
        return None

    def _disk_write(self, key: str, data: bytes, ctype: str) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            ext = _CTYPE_TO_EXT.get(ctype.lower(), ".jpg")
            target = self.cache_dir / f"{key}{ext}"
            tmp = self.cache_dir / f"{key}{ext}.tmp"
            tmp.write_bytes(data)
            tmp.replace(target)
            self._disk_writes_since_prune += 1
            if self._disk_writes_since_prune >= 50:
                self._disk_writes_since_prune = 0
                self._prune_disk_cache()
        except OSError as exc:
            logger.debug("写入封面磁盘缓存失败: %s", exc)

    def _prune_disk_cache(self) -> None:
        try:
            files = [p for p in self.cache_dir.iterdir() if p.is_file() and not p.name.endswith(".tmp")]
            if len(files) <= _DISK_MAX_FILES:
                return
            files.sort(key=lambda p: p.stat().st_mtime)
            for stale in files[: len(files) - _DISK_MAX_FILES]:
                try:
                    stale.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def _get_client(self, proxy: str) -> httpx.AsyncClient:
        key = (proxy or "").strip()
        client = self._clients.get(key)
        if client is not None and not client.is_closed:
            return client
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(8.0, connect=4.0),
            "follow_redirects": False,
            "trust_env": False,
            "limits": httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=60.0),
            "headers": {"User-Agent": "Mozilla/5.0"},
        }
        if key:
            kwargs["proxy"] = key
        client = httpx.AsyncClient(**kwargs)
        self._clients[key] = client
        return client

    async def _fetch_single_url(self, client: httpx.AsyncClient, start_url: str) -> tuple[bytes, str]:
        target = start_url
        resp: httpx.Response | None = None
        for _ in range(3):
            resp = await client.get(target)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location") or ""
                next_url = urljoin(target, loc)
                next_parsed = urlparse(next_url)
                if (
                    next_parsed.scheme.lower() not in ("http", "https")
                    or (next_parsed.hostname or "").lower() not in ALLOWED_IMAGE_HOSTS
                ):
                    raise ThumbnailProxyError(400, "重定向目标不在图片白名单内")
                target = next_url
                continue
            break

        if resp is None or resp.status_code >= 400:
            code = resp.status_code if resp is not None else 502
            raise ThumbnailProxyError(502, f"拉取封面图片失败 ({code})")
        ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        if not ctype.startswith("image/"):
            raise ThumbnailProxyError(502, "远端返回非图片内容")
        data = resp.content
        if len(data) > MAX_PROXY_IMAGE_BYTES:
            raise ThumbnailProxyError(413, "封面图片体积超限")
        return data, ctype

    async def _fetch_with_fallback(self, candidates: list[str], proxy: str) -> tuple[bytes, str]:
        client = self._get_client(proxy)
        last_err: ThumbnailProxyError | None = None
        async with self._sem:
            for cand in candidates:
                try:
                    return await self._fetch_single_url(client, cand)
                except ThumbnailProxyError as exc:
                    if exc.status_code in (400, 413):
                        raise
                    last_err = exc
                except Exception as exc:
                    last_err = ThumbnailProxyError(502, f"封面代理请求失败: {exc}")
        raise last_err or ThumbnailProxyError(502, "拉取封面图片失败")

    async def get_image(self, raw_url: str, *, proxy: str = "", size: str = "thumb") -> tuple[bytes, str]:
        cleaned = validate_image_url(raw_url)
        key = self._cache_key(cleaned, size)

        # 1. Fast memory LRU hit
        mem_hit = self._mem_get(key)
        if mem_hit is not None:
            return mem_hit

        # 2. Disk cache hit (offloaded so event loop stays responsive)
        disk_hit = await asyncio.to_thread(self._disk_read, key)
        if disk_hit is not None:
            self._mem_put(key, disk_hit[0], disk_hit[1])
            return disk_hit

        # 3. Negative cache hit to prevent repeated slow timeouts on broken thumbnails
        neg = self._neg_cache.get(key)
        if neg is not None:
            expires_at, status_code, detail = neg
            if time.monotonic() < expires_at:
                raise ThumbnailProxyError(status_code, detail)
            self._neg_cache.pop(key, None)

        # 4. Singleflight dedup for concurrent requests of the same image
        existing = self._inflight.get(key)
        if existing is not None:
            return await asyncio.shield(existing)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[bytes, str]] = loop.create_future()
        fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        self._inflight[key] = fut
        candidates = build_candidate_urls(cleaned, size=size)
        try:
            data, ctype = await self._fetch_with_fallback(candidates, proxy)
            self._mem_put(key, data, ctype)
            await asyncio.to_thread(self._disk_write, key, data, ctype)
            if not fut.done():
                fut.set_result((data, ctype))
            return data, ctype
        except ThumbnailProxyError as exc:
            if exc.status_code >= 500:
                self._neg_cache[key] = (time.monotonic() + _NEGATIVE_TTL_SEC, exc.status_code, exc.detail)
            if not fut.done():
                fut.set_exception(exc)
            raise
        except Exception as exc:
            err = ThumbnailProxyError(502, f"封面代理请求失败: {exc}")
            self._neg_cache[key] = (time.monotonic() + _NEGATIVE_TTL_SEC, err.status_code, err.detail)
            if not fut.done():
                fut.set_exception(err)
            raise err from exc
        finally:
            self._inflight.pop(key, None)

    async def close(self) -> None:
        clients = list(self._clients.values())
        self._clients.clear()
        for client in clients:
            try:
                await client.aclose()
            except Exception:
                pass
