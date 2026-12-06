"""Bilibili QR-code login session manager and automatic cookie refresh via bilibili-api-python."""
from __future__ import annotations

import asyncio
import base64
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import COOKIES_DIR
from app.core.cookies import cookie_path, parse_cookie_pairs, save_bilibili_credential, test_bilibili_cookie

logger = logging.getLogger(__name__)

_QR_SESSION_TTL = 300.0
_BILI_NET_LOCK = threading.RLock()
_ACTIVE_UPLOAD_COUNT = 0
_ACTIVE_UPLOAD_TIMEOUT = 600.0
_ACTIVE_UPLOAD_PROXY = ""


def is_bilibili_upload_active() -> bool:
    with _BILI_NET_LOCK:
        return _ACTIVE_UPLOAD_COUNT > 0


@contextmanager
def bilibili_upload_network_guard(*, proxy: str = "", timeout: float = 600.0):
    """Protect bilibili_api global request_settings while an upload is active."""
    global _ACTIVE_UPLOAD_COUNT, _ACTIVE_UPLOAD_TIMEOUT, _ACTIVE_UPLOAD_PROXY
    with _BILI_NET_LOCK:
        _ACTIVE_UPLOAD_COUNT += 1
        _ACTIVE_UPLOAD_TIMEOUT = max(float(timeout), 60.0)
        _ACTIVE_UPLOAD_PROXY = proxy or ""
        _configure_bili_network(proxy=_ACTIVE_UPLOAD_PROXY, timeout=_ACTIVE_UPLOAD_TIMEOUT)
    try:
        yield
    finally:
        with _BILI_NET_LOCK:
            _ACTIVE_UPLOAD_COUNT = max(0, _ACTIVE_UPLOAD_COUNT - 1)


def _configure_bili_network(proxy: str = "", timeout: float = 30.0) -> None:
    """Configure bilibili_api proxy, timeout, and curl_cffi browser impersonation safely."""
    from bilibili_api import request_settings

    with _BILI_NET_LOCK:
        # Never shrink global timeout or swap proxy out from under an active video upload.
        eff_timeout = max(float(timeout), _ACTIVE_UPLOAD_TIMEOUT) if _ACTIVE_UPLOAD_COUNT > 0 else float(timeout)
        eff_proxy = _ACTIVE_UPLOAD_PROXY if _ACTIVE_UPLOAD_COUNT > 0 else (proxy or "")
        request_settings.set_proxy(eff_proxy)
        request_settings.set("trust_env", False)
        request_settings.set_timeout(eff_timeout)
        try:
            import curl_cffi  # noqa: F401
            from bilibili_api import select_client

            select_client("curl_cffi")
            request_settings.set("impersonate", "chrome131")
        except Exception as exc:
            logger.debug("curl_cffi 伪装配置降级: %s", exc)


async def _fetch_buvid_pair() -> tuple[str, str]:
    try:
        from bilibili_api.login_v2 import get_buvid

        buvid3, buvid4 = await get_buvid()
        return str(buvid3 or ""), str(buvid4 or "")
    except Exception as exc:
        logger.warning("获取 B 站 buvid3/buvid4 失败（将忽略继续）: %s", exc)
        return "", ""


@dataclass
class _QrSession:
    session_id: str
    qr: Any
    created_at: float
    proxy: str = ""


class BiliQrLoginManager:
    """In-memory manager for interactive Web UI Bilibili QR login sessions."""

    def __init__(self) -> None:
        self._sessions: dict[str, _QrSession] = {}

    def _prune(self) -> None:
        now = time.monotonic()
        expired = [sid for sid, s in self._sessions.items() if now - s.created_at > _QR_SESSION_TTL]
        for sid in expired:
            self._sessions.pop(sid, None)

    async def start_login(self, *, proxy: str = "") -> dict[str, Any]:
        from bilibili_api.login_v2 import QrCodeLogin, QrCodeLoginChannel

        self._prune()
        _configure_bili_network(proxy=proxy, timeout=20.0)

        qr = QrCodeLogin(platform=QrCodeLoginChannel.WEB)
        await asyncio.wait_for(qr.generate_qrcode(), timeout=20.0)
        pic = qr.get_qrcode_picture()
        png_bytes = pic.content if pic is not None else b""
        if not png_bytes:
            raise RuntimeError("未能生成 B 站登录二维码图片")

        b64 = base64.b64encode(png_bytes).decode("ascii")
        sid = uuid.uuid4().hex
        self._sessions[sid] = _QrSession(
            session_id=sid,
            qr=qr,
            created_at=time.monotonic(),
            proxy=proxy,
        )
        return {
            "ok": True,
            "session_id": sid,
            "qr_data_url": f"data:image/png;base64,{b64}",
            "state": "scan",
            "message": "请使用手机 B 站客户端扫码登录",
        }

    def cancel_login(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    async def poll_login(
        self,
        session_id: str,
        *,
        cookies_dir: Path = COOKIES_DIR,
        proxy: str = "",
    ) -> dict[str, Any]:
        from bilibili_api.login_v2 import QrCodeLoginEvents

        self._prune()
        sess = self._sessions.get(session_id)
        if sess is None:
            return {
                "ok": False,
                "state": "timeout",
                "error": "二维码会话不存在或已过期，请重新获取",
            }

        eff_proxy = proxy or sess.proxy
        _configure_bili_network(proxy=eff_proxy, timeout=20.0)
        event = await asyncio.wait_for(sess.qr.check_state(), timeout=20.0)

        if event == QrCodeLoginEvents.SCAN:
            return {"ok": True, "state": "scan", "message": "等待手机扫码..."}
        if event == QrCodeLoginEvents.CONF:
            return {"ok": True, "state": "confirm", "message": "已扫码，请在手机端点击确认登录"}
        if event == QrCodeLoginEvents.TIMEOUT:
            self._sessions.pop(session_id, None)
            return {"ok": False, "state": "timeout", "error": "二维码已过期，请重新生成"}

        if event == QrCodeLoginEvents.DONE:
            cred = sess.qr.get_credential()
            self._sessions.pop(session_id, None)

            buvid3 = str(getattr(cred, "buvid3", "") or "")
            buvid4 = str(getattr(cred, "buvid4", "") or "")
            if not buvid3 or not buvid4:
                fetched_b3, fetched_b4 = await _fetch_buvid_pair()
                buvid3 = buvid3 or fetched_b3
                buvid4 = buvid4 or fetched_b4

            saved = save_bilibili_credential(
                sessdata=str(getattr(cred, "sessdata", "") or ""),
                bili_jct=str(getattr(cred, "bili_jct", "") or ""),
                dedeuserid=str(getattr(cred, "dedeuserid", "") or ""),
                buvid3=buvid3,
                buvid4=buvid4,
                ac_time_value=str(getattr(cred, "ac_time_value", "") or ""),
                source="qr_login",
                cookies_dir=cookies_dir,
            )
            if not saved.get("ok"):
                return {"ok": False, "state": "error", "error": saved.get("error", "保存 B 站凭证失败")}

            verify = await asyncio.to_thread(test_bilibili_cookie, cookies_dir, eff_proxy)
            uname = verify.get("uname") or "已登录用户"
            has_refresh = bool(getattr(cred, "ac_time_value", ""))
            return {
                "ok": True,
                "state": "done",
                "uname": uname,
                "has_refresh_token": has_refresh,
                "message": (
                    f"扫码登录成功：{uname}（已保存自动续期令牌）"
                    if has_refresh
                    else f"扫码登录成功：{uname}"
                ),
            }

        return {"ok": True, "state": "scan", "message": "等待扫码确认..."}


def build_bilibili_credential(pairs: dict[str, str], *, require_jct: bool = False):
    """Build a bilibili_api Credential from parsed cookie key-value pairs."""
    from bilibili_api.utils.network import Credential

    sessdata = pairs.get("SESSDATA") or ""
    bili_jct = pairs.get("bili_jct") or ""
    if not sessdata:
        raise ValueError("未找到 SESSDATA，请先导入有效的 B 站 Cookies")
    if require_jct and not bili_jct:
        raise ValueError("未找到 bili_jct，请先导入有效的 B 站 Cookies")
    return Credential(
        sessdata=sessdata,
        bili_jct=bili_jct or None,
        buvid3=pairs.get("buvid3") or pairs.get("BUVID3") or None,
        buvid4=pairs.get("buvid4") or pairs.get("BUVID4") or None,
        dedeuserid=pairs.get("DedeUserID") or pairs.get("dedeuserid") or None,
        ac_time_value=pairs.get("ac_time_value") or None,
    )


async def check_and_refresh_bilibili_cookie(
    *,
    cookies_dir: Path = COOKIES_DIR,
    proxy: str = "",
) -> dict[str, Any]:
    """Check whether Bilibili cookies need rotation and refresh in-place if ac_time_value is present."""
    path = cookie_path("bilibili", cookies_dir)
    if not path.exists():
        return {"ok": True, "refreshed": False, "reason": "missing"}

    try:
        pairs = parse_cookie_pairs(path)
    except Exception as exc:
        return {"ok": False, "refreshed": False, "error": f"解析 B 站 Cookies 失败: {exc}"}

    sessdata = pairs.get("SESSDATA", "")
    bili_jct = pairs.get("bili_jct", "")
    ac_time_value = pairs.get("ac_time_value", "")
    if not sessdata or not bili_jct:
        return {"ok": True, "refreshed": False, "reason": "incomplete"}
    if not ac_time_value:
        return {"ok": True, "refreshed": False, "reason": "no_refresh_token"}

    buvid3 = pairs.get("buvid3") or pairs.get("BUVID3") or ""
    buvid4 = pairs.get("buvid4") or pairs.get("BUVID4") or ""
    dedeuserid = pairs.get("DedeUserID") or pairs.get("dedeuserid") or ""
    cred = build_bilibili_credential(pairs, require_jct=True)

    try:
        _configure_bili_network(proxy=proxy, timeout=20.0)
        need_refresh = await asyncio.wait_for(cred.check_refresh(), timeout=20.0)
        if not need_refresh:
            return {"ok": True, "refreshed": False, "reason": "still_fresh"}

        await asyncio.wait_for(cred.refresh(), timeout=20.0)
        if not buvid3 or not buvid4:
            fetched_b3, fetched_b4 = await _fetch_buvid_pair()
            buvid3 = buvid3 or fetched_b3
            buvid4 = buvid4 or fetched_b4

        saved = save_bilibili_credential(
            sessdata=str(cred.sessdata or ""),
            bili_jct=str(cred.bili_jct or ""),
            dedeuserid=str(cred.dedeuserid or dedeuserid),
            buvid3=buvid3,
            buvid4=buvid4,
            ac_time_value=str(cred.ac_time_value or ac_time_value),
            source="auto_refresh",
            cookies_dir=cookies_dir,
        )
        if not saved.get("ok"):
            return {"ok": False, "refreshed": False, "error": saved.get("error", "保存刷新后凭证失败")}
        logger.info("B 站 Cookies 已自动续期并保存")
        return {"ok": True, "refreshed": True, "reason": "refreshed"}
    except Exception as exc:
        logger.warning("B 站 Cookies 自动续期检查/刷新失败（保留原凭证）: %s", exc)
        return {"ok": False, "refreshed": False, "error": str(exc)}
