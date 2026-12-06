"""Shared low-level utilities for core modules (proxy env, async callbacks, event bus)."""
from __future__ import annotations

import asyncio
import inspect
import os
from collections.abc import Callable
from typing import Any


def build_proxy_env(proxy: str = "") -> dict[str, str] | None:
    """Return a copy of os.environ with HTTP/HTTPS proxy vars set, or None if no proxy."""
    clean = (proxy or "").strip()
    if not clean:
        return None
    env = os.environ.copy()
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env[key] = clean
    return env


async def maybe_await(cb: Callable[..., Any] | None, *args: Any, **kwargs: Any) -> Any:
    """Invoke a sync or async callback safely."""
    if cb is None:
        return None
    ret = cb(*args, **kwargs)
    if inspect.isawaitable(ret):
        return await ret
    return ret


class EventBus:
    """Thread-safe bounded in-memory pub/sub bus for SSE subscribers (drop-oldest on backpressure)."""

    def __init__(self, maxsize: int = 64) -> None:
        self._maxsize = maxsize
        self._subscribers: dict[asyncio.Queue, asyncio.AbstractEventLoop | None] = {}

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._maxsize)
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        self._subscribers[q] = loop
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.pop(q, None)

    @staticmethod
    def _enqueue_nowait(q: asyncio.Queue, payload: dict[str, Any]) -> None:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            pass

    def publish(self, event: str, data: dict[str, Any] | None = None) -> None:
        payload = {"event": event, "data": data or {}}
        try:
            current_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        dead: list[asyncio.Queue] = []
        for q, target_loop in list(self._subscribers.items()):
            try:
                if target_loop is not None and target_loop.is_closed():
                    dead.append(q)
                    continue
                if target_loop is not None and target_loop is not current_loop:
                    target_loop.call_soon_threadsafe(self._enqueue_nowait, q, payload)
                else:
                    self._enqueue_nowait(q, payload)
            except Exception:
                dead.append(q)
        for q in dead:
            self._subscribers.pop(q, None)
