"""Cookie file storage, parsing, and online Bilibili login validation."""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import COOKIES_DIR

VALID_KINDS = {"youtube", "bilibili"}
_BILIBILI_REQUIRED = ("SESSDATA", "bili_jct")
_BILIBILI_EXTRA = ("buvid3", "buvid4", "DedeUserID")
_YOUTUBE_AUTH_HINTS = (
    "SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID",
    "LOGIN_INFO", "__Secure-1PSID", "__Secure-3PSID",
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
            other.unlink()

    if target.exists():
        backup_dir = cookies_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(target, backup_dir / f"{kind}-{ts}{target.suffix}")

    target.write_text(content, encoding="utf-8")
    return {"ok": True, **get_cookie_status(kind, cookies_dir)}


def get_cookie_status(kind: str, cookies_dir: Path = COOKIES_DIR) -> dict[str, Any]:
    if kind not in VALID_KINDS:
        return {"ok": False, "error": f"不支持的 cookies 类型: {kind}"}
    path = cookie_path(kind, cookies_dir)
    exists = path.exists()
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
    }


def parse_cookie_pairs(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("cookie_info", {}).get("cookies", []) or data.get("cookies", [])
        else:
            items = []
        return {
            str(c.get("name", "")): str(c.get("value", ""))
            for c in items
            if isinstance(c, dict) and c.get("name")
        }

    pairs: dict[str, str] = {}
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                pairs[parts[5]] = parts[6]
    return pairs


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
        with httpx.Client(proxy=proxy or None, timeout=8.0, follow_redirects=True) as client:
            resp = client.get(_BILIBILI_NAV_URL, headers=headers)
        payload = resp.json()
    except Exception as exc:
        return {"ok": False, "state": "unknown", "error": f"联网检测失败（网络或代理异常）: {exc}"}

    data = payload.get("data") or {}
    if payload.get("code") == 0 and data.get("isLogin"):
        uname = data.get("uname") or "已登录用户"
        return {"ok": True, "state": "valid", "uname": uname, "message": f"B 站登录有效：{uname}"}
    return {
        "ok": False,
        "state": "expired",
        "error": f"B 站登录已失效 (code={payload.get('code')})，请重新导出 Cookies",
    }


def test_youtube_cookie(cookies_dir: Path = COOKIES_DIR) -> dict[str, Any]:
    path = cookie_path("youtube", cookies_dir)
    if not path.exists():
        return {"ok": False, "state": "missing", "error": "尚未导入 YouTube Cookies（将尝试从 Edge 浏览器读取）"}
    try:
        pairs = parse_cookie_pairs(path)
    except Exception as exc:
        return {"ok": False, "state": "invalid", "error": f"YouTube Cookies 解析失败: {exc}"}
    if not pairs:
        return {"ok": False, "state": "invalid", "error": "未检测到有效 Netscape Cookies 行"}
    has_auth = any(k in pairs for k in _YOUTUBE_AUTH_HINTS)
    return {
        "ok": True,
        "state": "valid" if has_auth else "format_only",
        "message": (
            f"格式正常，含登录鉴权字段（共 {len(pairs)} 条）"
            if has_auth
            else f"格式正常（共 {len(pairs)} 条），未发现常见登录字段"
        ),
    }
