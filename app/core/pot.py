"""Managed local bgutil-pot PO Token HTTP sidecar for yt-dlp."""
from __future__ import annotations

import ctypes
import importlib.util
import json
import logging
import os
import signal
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
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS = 9


def _assign_process_to_kill_job(proc: Any) -> Any:
    """Bind a child Popen handle to a Windows Job Object so it dies with the parent process."""
    if os.name != "nt" or not hasattr(proc, "_handle"):
        return None
    try:
        from ctypes import wintypes

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _BasicLimitInfo(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
                ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _ExtendedLimitInfo(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimitInfo),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]

        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _ExtendedLimitInfo()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            k32.CloseHandle(job)
            return None
        if not k32.AssignProcessToJobObject(job, int(proc._handle)):
            k32.CloseHandle(job)
            return None
        return job
    except Exception as exc:
        logger.debug("绑定 Windows Job Object 失败（将忽略）: %s", exc)
        return None


def _close_job_handle(job: Any) -> None:
    if not job or os.name != "nt":
        return
    try:
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle(job)
    except Exception:
        pass


def _is_pid_running_pot(pid: int, binary_name: str = "bgutil-pot") -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            res = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=3,
                check=False,
            )
            if res.returncode != 0:
                return False
            out = res.stdout.decode(errors="replace").lower()
            return f'"{pid}"' in out and binary_name.lower() in out
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _terminate_pid(pid: int) -> None:
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4,
                check=False,
            )
        else:
            os.kill(pid, signal.SIGTERM)
    except Exception:
        pass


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
    try:
        return importlib.util.find_spec("yt_dlp_plugins.extractor.getpot_bgutil") is not None
    except ModuleNotFoundError:
        return False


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

    def __init__(self, binary_name: str = "bgutil-pot", state_dir: Path | None = None) -> None:
        self.binary_name = binary_name
        self._state_dir: Path | None = Path(state_dir) if state_dir is not None else None
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._adopted_pid: int | None = None
        self._stderr_fh: Any = None
        self._job_handle: Any = None
        self._base_url: str = DEFAULT_POT_URL
        self._running_url: str = ""
        self._running_proxy: str = ""

    def _pid_state_path(self) -> Path | None:
        if self._state_dir is None:
            return None
        return self._state_dir / "pot_server.json"

    def _stderr_log_path(self) -> Path | None:
        if self._state_dir is None:
            return None
        return self._state_dir / "logs" / "bgutil-pot.log"

    def _read_pid_state(self) -> dict[str, Any] | None:
        path = self._pid_state_path()
        if path is None or not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _write_pid_state(self, pid: int, target_url: str, proxy: str) -> None:
        path = self._pid_state_path()
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"pid": int(pid), "url": target_url, "proxy": proxy}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _clear_pid_state(self) -> None:
        path = self._pid_state_path()
        if path is None:
            return
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass

    def _close_stderr_fh(self) -> None:
        if self._stderr_fh is not None:
            try:
                self._stderr_fh.close()
            except Exception:
                pass
            self._stderr_fh = None

    def _read_stderr_tail(self, limit: int = 500) -> str:
        log_path = self._stderr_log_path()
        if log_path is None or not log_path.is_file():
            return ""
        try:
            raw = log_path.read_bytes()
            return raw[-limit:].decode(errors="replace").strip()
        except OSError:
            return ""

    def find_binary(self) -> Path | None:
        found = find_tool(self.binary_name)
        p = Path(found)
        return p if p.is_file() else None

    def _is_proc_alive(self) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            if self._adopted_pid is not None:
                if _is_pid_running_pot(self._adopted_pid, self.binary_name):
                    return True
                self._adopted_pid = None
                self._running_url = ""
                self._running_proxy = ""
                self._clear_pid_state()
            return False

    def start(self, base_url: str = DEFAULT_POT_URL, *, proxy: str = "") -> dict[str, Any]:
        target_url = (base_url or DEFAULT_POT_URL).strip().rstrip("/")
        clean_proxy = (proxy or "").strip()

        with self._lock:
            self._base_url = target_url
            is_local, host, port = _parse_local_endpoint(target_url)

            # Reclaim or adopt orphaned managed sidecar across restarts if state_dir is enabled.
            if not self._is_proc_alive() and self._state_dir is not None:
                saved = self._read_pid_state()
                if saved:
                    saved_pid = int(saved.get("pid") or 0)
                    saved_url = str(saved.get("url") or "").strip().rstrip("/")
                    saved_proxy = str(saved.get("proxy") or "").strip()
                    if _is_pid_running_pot(saved_pid, self.binary_name):
                        if saved_url != target_url or saved_proxy != clean_proxy:
                            logger.info(
                                "检测到残留 PO Token 进程 (pid=%s) 配置已过时，正在清理并按新配置重启",
                                saved_pid,
                            )
                            _terminate_pid(saved_pid)
                            self._clear_pid_state()
                        elif ping_pot_server(target_url, timeout=1.0).get("ok"):
                            self._adopted_pid = saved_pid
                            self._running_url = saved_url
                            self._running_proxy = saved_proxy
                            logger.info("已重新接管本地 PO Token 服务 (pid=%s, url=%s)", saved_pid, target_url)
                            return self.status(target_url)
                    else:
                        self._clear_pid_state()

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
                self._close_stderr_fh()
                _close_job_handle(self._job_handle)
                self._job_handle = None

            if not self._is_proc_alive():
                cmd = [str(binary), "server", "--host", host, "--port", str(port)]
                env = build_proxy_env(clean_proxy) or os.environ.copy()
                self._close_stderr_fh()
                stderr_target: Any = subprocess.DEVNULL
                log_path = self._stderr_log_path()
                if log_path is not None:
                    try:
                        log_path.parent.mkdir(parents=True, exist_ok=True)
                        self._stderr_fh = open(log_path, "wb")
                        stderr_target = self._stderr_fh
                    except OSError:
                        self._stderr_fh = None
                        stderr_target = subprocess.DEVNULL

                kwargs: dict[str, Any] = {
                    "stdout": subprocess.DEVNULL,
                    "stderr": stderr_target,
                    "env": env,
                }
                if os.name == "nt":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

                try:
                    self._proc = subprocess.Popen(cmd, **kwargs)
                    self._adopted_pid = None
                    self._running_url = target_url
                    self._running_proxy = clean_proxy
                    self._job_handle = _assign_process_to_kill_job(self._proc)
                    self._write_pid_state(self._proc.pid, target_url, clean_proxy)
                    logger.info("已启动本地 PO Token 服务: %s (pid=%s, url=%s)", binary.name, self._proc.pid, target_url)
                except OSError as exc:
                    logger.warning("启动 PO Token 服务失败: %s", exc)
                    self._proc = None
                    self._running_url = ""
                    self._running_proxy = ""
                    self._close_stderr_fh()
                    return self.status(target_url)

            # Wait briefly for /ping readiness
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if ping_pot_server(target_url, timeout=0.6).get("ok"):
                    break
                if self._proc is not None and self._proc.poll() is not None:
                    rc = self._proc.returncode
                    self._proc = None
                    self._running_url = ""
                    self._running_proxy = ""
                    self._close_stderr_fh()
                    _close_job_handle(self._job_handle)
                    self._job_handle = None
                    self._clear_pid_state()
                    tail = self._read_stderr_tail()
                    if tail:
                        logger.warning("PO Token 服务进程提前退出 (code=%s): %s", rc, tail)
                    else:
                        logger.warning("PO Token 服务进程提前退出 (code=%s)", rc)
                    break
                time.sleep(0.15)

            return self.status(target_url)

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            adopted_pid = self._adopted_pid
            job = self._job_handle
            self._proc = None
            self._adopted_pid = None
            self._job_handle = None
            self._running_url = ""
            self._running_proxy = ""
            self._close_stderr_fh()
            self._clear_pid_state()

        stopped_any = False
        if proc is not None and proc.poll() is None:
            stopped_any = True
            try:
                proc.terminate()
                proc.wait(timeout=4)
            except Exception:
                try:
                    if os.name == "nt" and proc.pid:
                        _terminate_pid(int(proc.pid))
                    else:
                        proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
        elif adopted_pid is not None and _is_pid_running_pot(adopted_pid, self.binary_name):
            stopped_any = True
            _terminate_pid(adopted_pid)

        _close_job_handle(job)
        if stopped_any:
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
