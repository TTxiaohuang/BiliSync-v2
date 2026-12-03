"""Unified async/sync subprocess runner with timeout, cancel, and clean reaping."""
from __future__ import annotations

import asyncio
import inspect
import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

logger = logging.getLogger(__name__)


class CommandTimeoutError(RuntimeError):
    """Raised when a subprocess exceeds its timeout and was killed."""


@dataclass
class CommandResult:
    returncode: int
    stdout: bytes
    stderr: bytes
    cancelled: bool = False


async def _terminate_and_reap(process: asyncio.subprocess.Process) -> None:
    try:
        process.terminate()
    except (ProcessLookupError, OSError):
        pass
    try:
        await asyncio.wait_for(process.wait(), timeout=3.0)
        return
    except Exception:
        pass
    try:
        process.kill()
    except (ProcessLookupError, OSError):
        pass
    try:
        await asyncio.wait_for(process.wait(), timeout=5.0)
    except Exception:
        pass


def run_command_sync(
    command: list[str],
    *,
    env: dict | None = None,
    timeout: float | None = None,
    check: bool = False,
) -> CommandResult:
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CommandTimeoutError(f"命令超时（{timeout}秒）: {command[0]}") from exc

    if check and completed.returncode != 0:
        tail = (completed.stderr or b"").decode(errors="replace")[-200:]
        raise RuntimeError(f"命令失败 ({completed.returncode}): {command[0]} — {tail}")

    return CommandResult(completed.returncode, completed.stdout or b"", completed.stderr or b"")


async def run_command(
    command: list[str],
    *,
    env: dict | None = None,
    timeout: float | None = None,
    cancel_check: Callable[[], bool] | None = None,
    on_line: Callable[[str], object] | None = None,
    stream: str = "stderr",
) -> CommandResult:
    """Execute command asynchronously with clean timeout & cancellation."""
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except (NotImplementedError, OSError) as exc:
        logger.warning("异步子进程不可用 (%s)，降级同步执行: %s", exc, command[0])
        return await asyncio.to_thread(run_command_sync, command, env=env, timeout=timeout)

    if on_line is None:
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            await _terminate_and_reap(process)
            raise CommandTimeoutError(f"命令超时（{timeout}秒）: {command[0]}") from exc
        except asyncio.CancelledError:
            await _terminate_and_reap(process)
            raise
        return CommandResult(process.returncode or 0, stdout or b"", stderr or b"")

    selected = process.stderr if stream == "stderr" else process.stdout
    other = process.stdout if stream == "stderr" else process.stderr
    other_task = asyncio.create_task(other.read()) if other else None
    chunks: list[bytes] = []

    async def _cleanup_other() -> bytes:
        if other_task is None:
            return b""
        if not other_task.done():
            other_task.cancel()
        try:
            res = await other_task
            return res if isinstance(res, bytes) else b""
        except (asyncio.CancelledError, Exception):
            return b""

    try:
        async with asyncio.timeout(timeout):
            while True:
                if cancel_check and cancel_check():
                    await _terminate_and_reap(process)
                    await _cleanup_other()
                    return CommandResult(
                        process.returncode if process.returncode is not None else -1,
                        b"",
                        b"".join(chunks),
                        cancelled=True,
                    )
                try:
                    line = await asyncio.wait_for(selected.readline(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                if not line:
                    break
                chunks.append(line)
                text = line.decode(errors="replace").rstrip("\r\n")
                cb_ret = on_line(text)
                if inspect.isawaitable(cb_ret):
                    await cb_ret
            await process.wait()
            other_bytes = await other_task if other_task else b""
    except TimeoutError as exc:
        await _terminate_and_reap(process)
        await _cleanup_other()
        raise CommandTimeoutError(f"命令超时（{timeout}秒）: {command[0]}") from exc
    except asyncio.CancelledError:
        await _terminate_and_reap(process)
        await _cleanup_other()
        raise

    selected_bytes = b"".join(chunks)
    stdout_bytes = selected_bytes if stream == "stdout" else other_bytes
    stderr_bytes = selected_bytes if stream == "stderr" else other_bytes
    return CommandResult(process.returncode or 0, stdout_bytes, stderr_bytes)
