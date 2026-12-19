"""Cookie file storage, parsing, and online Bilibili login validation."""
from __future__ import annotations

import json
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import COOKIES_DIR

VALID_KINDS = {"youtube", "bilibili"}
_BILIBILI_REQUIRED = ("SESSDATA", "bili_jct")
_BILIBILI_EXTRA = ("buvid3", "buvid4", "DedeUserID")
_BILIBILI_ALL_KEYS = ("SESSDATA", "bili_jct", "buvid3", "buvid4", "DedeUserID", "ac_time_value")
_YOUTUBE_REQUIRED_LOGIN = "LOGIN_INFO"
_YOUTUBE_SID_KEYS = ("SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID")
_YOUTUBE_PARTIAL_HINTS = (
    "__Secure-3PAPISID", "__Secure-3PSID", "__Secure-1PSIDTS",
    "__Secure-3PSIDTS", "__Secure-3PSIDCC", "SAPISID", "__Secure-1PAPISID",
)
_BILIBILI_NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _target_suffix(filename: str, content: str) -> str:
    if Path(filename).suffix.lower() == ".json":
        return ".json"
    stripped = content.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        return ".json"
    return ".txt"


def cookie_path(kind: str, cookies_dir: Path = COOKIES_DIR, suffix: str | None = None) -> Path:
    if kind not in VALID_KINDS:
        raise ValueError(f"不支持的 cookies 类型: {kind}")
    if kind == "youtube":
        return cookies_dir / "youtube.txt"
    if suffix:
        return cookies_dir / f"bilibili{suffix}"
    for ext in (".json", ".txt"):
        candidate = cookies_dir / f"bilibili{ext}"
        if candidate.exists():
            return candidate
    return cookies_dir / "bilibili.txt"


_MAX_COOKIE_BACKUPS = 5
_YT_COOKIE_TEST_CACHE: dict[str, tuple[int, int, float, dict[str, Any]]] = {}
_YT_COOKIE_CACHE_TTL = 60.0


def _backup_cookie_file(src: Path, kind: str, cookies_dir: Path) -> None:
    if not src.exists():
        return
    backup_dir = cookies_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    shutil.copy2(src, backup_dir / f"{kind}-{ts}{src.suffix}")
    existing = sorted(
        backup_dir.glob(f"{kind}-*.*"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in existing[_MAX_COOKIE_BACKUPS:]:
        try:
            stale.unlink()
        except OSError:
            pass


def save_cookie(kind: str, filename: str, content: str, cookies_dir: Path = COOKIES_DIR) -> dict[str, Any]:
    if kind not in VALID_KINDS:
        return {"ok": False, "error": f"不支持的 cookies 类型: {kind}"}
    if not content or not content.strip():
        return {"ok": False, "error": "cookies 内容为空"}

    cookies_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".txt" if kind == "youtube" else _target_suffix(filename, content)
    target = cookies_dir / (f"youtube{suffix}" if kind == "youtube" else f"bilibili{suffix}")

    if kind == "bilibili":
        other = cookies_dir / ("bilibili.txt" if suffix == ".json" else "bilibili.json")
        if other.exists():
            _backup_cookie_file(other, kind, cookies_dir)
            other.unlink()

    if target.exists():
        _backup_cookie_file(target, kind, cookies_dir)

    target.write_text(content, encoding="utf-8")
    if kind == "youtube":
        _YT_COOKIE_TEST_CACHE.pop(str(target.resolve()), None)
    return {"ok": True, **get_cookie_status(kind, cookies_dir)}


def save_bilibili_credential(
    *,
    sessdata: str,
    bili_jct: str,
    dedeuserid: str = "",
    buvid3: str = "",
    buvid4: str = "",
    ac_time_value: str = "",
    source: str = "qr_login",
    cookies_dir: Path = COOKIES_DIR,
) -> dict[str, Any]:
    """Persist Bilibili credentials (including ac_time_value for auto-refresh) as bilibili.json."""
    if not sessdata or not bili_jct:
        return {"ok": False, "error": "B 站凭证缺少 SESSDATA 或 bili_jct"}

    cookies_list = [
        {"name": "SESSDATA", "value": sessdata},
        {"name": "bili_jct", "value": bili_jct},
    ]
    if dedeuserid:
        cookies_list.append({"name": "DedeUserID", "value": str(dedeuserid)})
    if buvid3:
        cookies_list.append({"name": "buvid3", "value": buvid3})
    if buvid4:
        cookies_list.append({"name": "buvid4", "value": buvid4})

    payload = {
        "source": source,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "ac_time_value": ac_time_value or "",
        "cookie_info": {"cookies": cookies_list},
    }
    return save_cookie(
        "bilibili",
        "bilibili.json",
        json.dumps(payload, ensure_ascii=False, indent=2),
        cookies_dir,
    )


def get_cookie_status(kind: str, cookies_dir: Path = COOKIES_DIR) -> dict[str, Any]:
    if kind not in VALID_KINDS:
        return {"ok": False, "error": f"不支持的 cookies 类型: {kind}"}
    path = cookie_path(kind, cookies_dir)
    exists = path.exists()
    extra: dict[str, Any] = {}
    if exists and kind == "bilibili":
        try:
            pairs = parse_cookie_pairs(path)
            extra["has_refresh_token"] = bool(pairs.get("ac_time_value"))
        except Exception:
            extra["has_refresh_token"] = False
    return {
        "ok": True,
        "kind": kind,
        "exists": exists,
        "filename": path.name,
        "path": str(path.resolve()),
        "size_bytes": path.stat().st_size if exists else 0,
        "updated_at": (
            datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
            if exists else ""
        ),
        **extra,
    }


def _parse_netscape_entries(path: Path) -> list[dict[str, Any]]:
    """Parse Netscape cookie lines (including #HttpOnly_ prefixed entries)."""
    entries: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for raw_line in f:
            line = raw_line.rstrip("\r\n")
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#HttpOnly_"):
                line = stripped[len("#HttpOnly_"):]
            elif stripped.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain = parts[0].strip().lower()
            try:
                expires = int(parts[4].strip())
            except ValueError:
                expires = 0
            name = parts[5].strip()
            value = parts[6].strip()
            if not name:
                continue
            entries.append({
                "domain": domain,
                "expires": expires,
                "name": name,
                "value": value,
            })
    return entries


def parse_cookie_pairs(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            cookie_info = data.get("cookie_info")
            info_cookies = cookie_info.get("cookies") if isinstance(cookie_info, dict) else None
            items = info_cookies or data.get("cookies") or []
        else:
            items = []
        pairs = {
            str(c.get("name", "")): str(c.get("value", ""))
            for c in items
            if isinstance(c, dict) and c.get("name")
        }
        if isinstance(data, dict):
            for top_key in _BILIBILI_ALL_KEYS:
                val = data.get(top_key) or data.get(top_key.lower())
                if val and top_key not in pairs:
                    pairs[top_key] = str(val)
        return pairs

    return {entry["name"]: entry["value"] for entry in _parse_netscape_entries(path)}


def test_bilibili_cookie(cookies_dir: Path = COOKIES_DIR, proxy: str = "") -> dict[str, Any]:
    path = cookie_path("bilibili", cookies_dir)
    if not path.exists():
        return {"ok": False, "state": "missing", "error": "尚未导入 B 站 Cookies"}
    try:
        pairs = parse_cookie_pairs(path)
    except Exception as exc:
        return {"ok": False, "state": "invalid", "error": f"Cookies 解析失败: {exc}"}

    missing = [k for k in _BILIBILI_REQUIRED if not pairs.get(k)]
    if missing:
        return {"ok": False, "state": "invalid", "error": f"缺少必要字段: {', '.join(missing)}"}

    names = tuple(k for k in (_BILIBILI_REQUIRED + _BILIBILI_EXTRA) if pairs.get(k))
    cookie_header = "; ".join(f"{k}={pairs[k]}" for k in names)
    headers = {
        "Cookie": cookie_header,
        "User-Agent": _UA,
        "Referer": "https://www.bilibili.com/",
    }
    try:
        import httpx
        with httpx.Client(proxy=proxy or None, timeout=8.0, follow_redirects=True, trust_env=False) as client:
            resp = client.get(_BILIBILI_NAV_URL, headers=headers)
        payload = resp.json()
    except Exception as exc:
        return {"ok": False, "state": "unknown", "error": f"联网检测失败（网络或代理异常）: {exc}"}

    data = payload.get("data") or {}
    if payload.get("code") == 0 and data.get("isLogin"):
        uname = data.get("uname") or "已登录用户"
        has_refresh = bool(pairs.get("ac_time_value"))
        suffix = "（支持自动续期）" if has_refresh else "（无刷新令牌，建议改用扫码登录以支持自动续期）"
        return {
            "ok": True,
            "state": "valid",
            "uname": uname,
            "has_refresh_token": has_refresh,
            "message": f"B 站登录有效：{uname}{suffix}",
        }
    return {
        "ok": False,
        "state": "expired",
        "error": f"B 站登录已失效 (code={payload.get('code')})，请重新导出 Cookies",
    }


def _is_youtube_domain(domain: str) -> bool:
    clean = (domain or "").lstrip(".").lower()
    return clean == "youtube.com" or clean.endswith(".youtube.com")


def test_youtube_cookie(cookies_dir: Path = COOKIES_DIR) -> dict[str, Any]:
    path = cookie_path("youtube", cookies_dir)
    if not path.exists():
        return {"ok": False, "state": "missing", "error": "尚未导入 YouTube Cookies（将按策略使用无 Cookie + PO Token 模式）"}

    cache_key = str(path.resolve())
    try:
        st = path.stat()
        mtime_ns = st.st_mtime_ns
        size = st.st_size
    except OSError:
        mtime_ns = -1
        size = -1

    now_mono = time.monotonic()
    cached = _YT_COOKIE_TEST_CACHE.get(cache_key)
    if cached and cached[0] == mtime_ns and cached[1] == size and (now_mono - cached[2]) < _YT_COOKIE_CACHE_TTL:
        return dict(cached[3])

    try:
        entries = _parse_netscape_entries(path)
    except Exception as exc:
        return {"ok": False, "state": "invalid", "error": f"YouTube Cookies 解析失败: {exc}"}
    if not entries:
        res = {"ok": False, "state": "invalid", "error": "未检测到有效 Netscape Cookies 行"}
        _YT_COOKIE_TEST_CACHE[cache_key] = (mtime_ns, size, now_mono, res)
        return dict(res)

    yt_entries = [e for e in entries if _is_youtube_domain(e["domain"])]
    if not yt_entries:
        res = {"ok": False, "state": "invalid", "error": "未检测到 youtube.com 域名的 Cookies"}
        _YT_COOKIE_TEST_CACHE[cache_key] = (mtime_ns, size, now_mono, res)
        return dict(res)

    now_ts = int(datetime.now().timestamp())
    active_yt: dict[str, dict[str, Any]] = {}
    expired_yt: set[str] = set()
    for e in yt_entries:
        name = e["name"]
        exp = e["expires"]
        if exp > 0 and exp <= now_ts:
            expired_yt.add(name)
        elif e["value"]:
            active_yt[name] = e

    has_login_info = _YOUTUBE_REQUIRED_LOGIN in active_yt
    has_sid = any(k in active_yt for k in _YOUTUBE_SID_KEYS)

    if has_login_info and has_sid:
        res = {
            "ok": True,
            "state": "valid",
            "message": f"登录鉴权有效（含 LOGIN_INFO 及 SAPISID，共 {len(active_yt)} 条有效 YouTube Cookies）",
        }
    elif _YOUTUBE_REQUIRED_LOGIN in expired_yt or (
        not has_sid and any(k in expired_yt for k in _YOUTUBE_SID_KEYS)
    ):
        res = {
            "ok": False,
            "state": "expired",
            "error": "YouTube 登录 Cookies 已过期（核心鉴权字段已失效），请通过无痕窗口重新导出",
        }
    elif not has_login_info and any(k in active_yt for k in _YOUTUBE_PARTIAL_HINTS):
        res = {
            "ok": False,
            "state": "expired",
            "error": "YouTube 登录态已失效（缺少 LOGIN_INFO，疑似被 YouTube 轮换清除），请通过无痕窗口重新导出 Cookies",
        }
    else:
        res = {
            "ok": False,
            "state": "invalid",
            "error": "缺少 YouTube 核心登录鉴权字段（LOGIN_INFO / SAPISID），请确认已登录 YouTube 后重新导出",
        }

    _YT_COOKIE_TEST_CACHE[cache_key] = (mtime_ns, size, now_mono, res)
    return dict(res)
