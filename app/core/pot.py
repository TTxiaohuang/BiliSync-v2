"""Managed local bgutil-pot PO Token HTTP sidecar for yt-dlp."""
from __future__ import annotations

import importlib.util
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import BASE_DIR, DATA_DIR, find_tool
from app.core.utils import build_proxy_env

logger = logging.getLogger(__name__)

DEFAULT_POT_URL = "http://127.0.0.1:4416"
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def find_pot_plugin_dir() -> Path | None:
    """Locate local yt-dlp --plugin-dirs root containing bgutil-rs/yt_dlp_plugins/extractor/getpot_bgutil.py."""
    for root in (
        DATA_DIR / "tools" / "yt-dlp-plugins",
        BASE_DIR / "tools" / "yt-dlp-plugins",
    ):
        if (root / "bgutil-rs" / "yt_dlp_plugins" / "extractor" / "getpot_bgutil.py").is_file():
            return root
    return None


def is_pot_plugin_installed() -> bool:
    """Return True if the bgutil PO Token yt-dlp plugin is available (local dir or site-packages)."""
    if find_pot_plugin_dir() is not None:
        return True
    return importlib.util.find_spec("yt_dlp_plugins.extractor.getpot_bgutil") is not None


def _parse_local_endpoint(base_url: str) -> tuple[bool, str, int]:
    raw = (base_url or DEFAULT_POT_URL).strip()
    parsed = urlparse(raw if "://" in raw else f"http://{raw}")
    host = (parsed.hostname or "127.0.0.1").lower()
    port = parsed.port or 4416
    return (host in _LOCAL_HOSTS), host, port


def ping_pot_server(base_url: str = DEFAULT_POT_URL, timeout: float = 1.5) -> dict[str, Any]:
    url = (base_url or DEFAULT_POT_URL).strip().rstrip("/") + "/ping"
    try:
        # Disable env proxy so localhost/127.0.0.1 never routes through system HTTP proxy.
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            resp = client.get(url)
        if resp.status_code == 200:
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            return {
                "ok": True,
                "version": str(data.get("version") or ""),
                "uptime": data.get("server_uptime"),
            }
        return {"ok": False, "error": f"HTTP {resp.status_code}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class PotServerManager:
    """Starts/stops local bgutil-pot.exe sidecar automatically with BiliSync lifespan."""

    def __init__(self, binary_name: str = "bgutil-pot") -> None:
        self.binary_name = binary_name
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._base_url: str = DEFAULT_POT_URL
        self._running_url: str = ""
        self._running_proxy: str = ""

    def find_binary(self) -> Path | None:
        found = find_tool(self.binary_name)
        p = Path(found)
        return p if p.is_file() else None

    def _is_proc_alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def start(self, base_url: str = DEFAULT_POT_URL, *, proxy: str = "") -> dict[str, Any]:
        target_url = (base_url or DEFAULT_POT_URL).strip().rstrip("/")
        clean_proxy = (proxy or "").strip()

        with self._lock:
            self._base_url = target_url
            is_local, host, port = _parse_local_endpoint(target_url)

            # Restart managed sidecar if endpoint or proxy changed so new settings take effect.
            if self._is_proc_alive() and (
                self._running_url != target_url or self._running_proxy != clean_proxy
            ):
                logger.info(
                    "PO Token 配置已变更（url=%s, proxy=%s），正在重启托管服务",
                    target_url,
                    "已配置" if clean_proxy else "直连",
                )
                self.stop()

            if ping_pot_server(target_url, timeout=1.0).get("ok"):
                return self.status(target_url)

            if not is_local:
                return self.status(target_url)

            binary = self.find_binary()
            if binary is None:
                logger.warning("未找到 %s 可执行文件，无法自动启动 PO Token 服务", self.binary_name)
                return self.status(target_url)

            # Clean up any exited process handle
            if self._proc is not None and self._proc.poll() is not None:
                self._proc = None
                self._running_url = ""
                self._running_proxy = ""

            if not self._is_proc_alive():
                cmd = [str(binary), "server", "--host", host, "--port", str(port)]
                env = build_proxy_env(clean_proxy) or os.environ.copy()
                kwargs: dict[str, Any] = {
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL,
                    "env": env,
                }
                if os.name == "nt":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

                try:
                    self._proc = subprocess.Popen(cmd, **kwargs)
                    self._running_url = target_url
                    self._running_proxy = clean_proxy
                    logger.info("已启动本地 PO Token 服务: %s (pid=%s, url=%s)", binary.name, self._proc.pid, target_url)
                except OSError as exc:
                    logger.warning("启动 PO Token 服务失败: %s", exc)
                    self._proc = None
                    self._running_url = ""
                    self._running_proxy = ""
                    return self.status(target_url)

            # Wait briefly for /ping readiness
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if ping_pot_server(target_url, timeout=0.6).get("ok"):
                    break
                if self._proc is not None and self._proc.poll() is not None:
                    logger.warning("PO Token 服务进程提前退出 (code=%s)", self._proc.returncode)
                    self._proc = None
                    self._running_url = ""
                    self._running_proxy = ""
                    break
                time.sleep(0.15)

            return self.status(target_url)

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._running_url = ""
            self._running_proxy = ""
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=4)
        except Exception:
            try:
                if os.name == "nt" and proc.pid:
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=4,
                        check=False,
                    )
                else:
                    proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        logger.info("已停止托管的 PO Token 服务")

    def status(self, base_url: str | None = None) -> dict[str, Any]:
        target_url = (base_url or self._base_url or DEFAULT_POT_URL).strip().rstrip("/")
        binary = self.find_binary()
        plugin_ok = is_pot_plugin_installed()
        ping = ping_pot_server(target_url, timeout=1.2)
        running = bool(ping.get("ok"))
        managed = self._is_proc_alive()
        version = str(ping.get("version") or "")

        if running and plugin_ok:
            msg = f"运行中（v{version or 'ok'} · {'托管' if managed else '外部'} · {target_url}）"
        elif running and not plugin_ok:
            msg = "服务端已运行，但缺少 yt-dlp 插件 bgutil-ytdlp-pot-provider"
        elif binary is None:
            msg = "未检测到 bgutil-pot 可执行文件（请放到 data/tools/bgutil-pot.exe）"
        else:
            msg = f"未运行（{target_url}）"

        return {
            "ok": running and plugin_ok,
            "running": running,
            "managed": managed,
            "plugin_installed": plugin_ok,
            "binary_found": binary is not None,
            "binary_path": str(binary) if binary else "",
            "base_url": target_url,
            "version": version,
            "message": msg,
        }
