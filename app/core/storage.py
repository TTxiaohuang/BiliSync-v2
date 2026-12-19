"""Download storage routing: optional RAM disk priority with automatic local-disk fallback."""
from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

# DASH video+audio download followed by ffmpeg remux/merge peaks at ~2x final file size.
RAMDISK_MERGE_HEADROOM_FACTOR = 2.2
RAMDISK_MIN_FREE_MARGIN_BYTES = 128 * 1024 * 1024  # 128 MiB safety buffer
LOCAL_DISK_MIN_FREE_BYTES = 512 * 1024 * 1024  # 512 MiB minimum free space for local download directory
_WINDOWS_DRIVE_ONLY_RE = re.compile(r"^[A-Za-z]:$")

_DISK_FULL_HINTS = (
    "no space left on device",
    "there is not enough space",
    "not enough space on the disk",
    "insufficient disk space",
    "disk full",
    "磁盘空间不足",
    "没有足够的空间",
    "winerror 112",
    "errno 28",
)


def format_bytes(num_bytes: int | float) -> str:
    val = max(0.0, float(num_bytes))
    if val >= 1024 ** 3:
        return f"{val / (1024 ** 3):.2f} GB"
    if val >= 1024 ** 2:
        return f"{val / (1024 ** 2):.0f} MB"
    if val >= 1024:
        return f"{val / 1024:.0f} KB"
    return f"{int(val)} B"


def is_disk_full_error(error_msg: str) -> bool:
    low = (error_msg or "").lower()
    return any(hint in low for hint in _DISK_FULL_HINTS)


def normalize_ramdisk_path(raw: str) -> Path | None:
    """Parse a user-supplied RAM disk path into an absolute Path, or None if empty/invalid."""
    cleaned = (raw or "").strip().strip('"').strip("'")
    if not cleaned:
        return None
    if os.name == "nt" and _WINDOWS_DRIVE_ONLY_RE.match(cleaned):
        cleaned = f"{cleaned}\\"
    path = Path(cleaned)
    if not path.is_absolute():
        return None
    return path


def _safe_resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path


def inspect_ramdisk_path(
    raw_path: str,
    *,
    default_downloads_dir: Path | None = None,
    create_subdir: bool = True,
) -> dict[str, Any]:
    """Check whether a RAM disk path exists, is writable, and report free/total space."""
    cleaned = (raw_path or "").strip()
    if not cleaned:
        return {
            "ok": False,
            "path": "",
            "exists": False,
            "writable": False,
            "same_as_default": False,
            "total_bytes": 0,
            "free_bytes": 0,
            "total_gb": 0.0,
            "free_gb": 0.0,
            "recommended_max_video_mb": 0,
            "message": "请先填写内存盘路径（例如 R:\\ 或 R:\\BiliSync）",
        }

    target = normalize_ramdisk_path(cleaned)
    if target is None:
        return {
            "ok": False,
            "path": cleaned,
            "exists": False,
            "writable": False,
            "same_as_default": False,
            "total_bytes": 0,
            "free_bytes": 0,
            "total_gb": 0.0,
            "free_gb": 0.0,
            "recommended_max_video_mb": 0,
            "message": "请输入绝对路径（例如 R:\\ 或 R:\\BiliSync）",
        }

    anchor = Path(target.anchor) if target.anchor else target
    if not anchor.exists():
        return {
            "ok": False,
            "path": str(target),
            "exists": False,
            "writable": False,
            "same_as_default": False,
            "total_bytes": 0,
            "free_bytes": 0,
            "total_gb": 0.0,
            "free_gb": 0.0,
            "recommended_max_video_mb": 0,
            "message": f"目标磁盘 {anchor} 不存在，请确认内存盘已挂载",
        }

    if target.exists() and not target.is_dir():
        return {
            "ok": False,
            "path": str(target),
            "exists": True,
            "writable": False,
            "same_as_default": False,
            "total_bytes": 0,
            "free_bytes": 0,
            "total_gb": 0.0,
            "free_gb": 0.0,
            "recommended_max_video_mb": 0,
            "message": f"目标路径不是有效目录：{target}",
        }

    if not target.exists():
        if not create_subdir:
            return {
                "ok": False,
                "path": str(target),
                "exists": False,
                "writable": False,
                "same_as_default": False,
                "total_bytes": 0,
                "free_bytes": 0,
                "total_gb": 0.0,
                "free_gb": 0.0,
                "recommended_max_video_mb": 0,
                "message": f"目标目录不存在：{target}",
            }
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "ok": False,
                "path": str(target),
                "exists": False,
                "writable": False,
                "same_as_default": False,
                "total_bytes": 0,
                "free_bytes": 0,
                "total_gb": 0.0,
                "free_gb": 0.0,
                "recommended_max_video_mb": 0,
                "message": f"无法创建目标目录 {target}：{exc}",
            }

    probe_file = target / f".bilisync_probe_{os.getpid()}_{uuid.uuid4().hex[:8]}.tmp"
    try:
        probe_file.write_bytes(b"ok")
    except OSError as exc:
        return {
            "ok": False,
            "path": str(target),
            "exists": True,
            "writable": False,
            "same_as_default": False,
            "total_bytes": 0,
            "free_bytes": 0,
            "total_gb": 0.0,
            "free_gb": 0.0,
            "recommended_max_video_mb": 0,
            "message": f"目标目录不可写：{exc}",
        }
    finally:
        try:
            if probe_file.exists():
                probe_file.unlink()
        except OSError:
            pass

    try:
        usage = shutil.disk_usage(target)
    except OSError as exc:
        return {
            "ok": False,
            "path": str(target),
            "exists": True,
            "writable": True,
            "same_as_default": False,
            "total_bytes": 0,
            "free_bytes": 0,
            "total_gb": 0.0,
            "free_gb": 0.0,
            "recommended_max_video_mb": 0,
            "message": f"无法读取磁盘剩余空间：{exc}",
        }

    same_as_default = bool(
        default_downloads_dir is not None
        and _safe_resolve(target) == _safe_resolve(default_downloads_dir)
    )
    usable_for_merge = max(0, usage.total - RAMDISK_MIN_FREE_MARGIN_BYTES)
    rec_mb = int(usable_for_merge / RAMDISK_MERGE_HEADROOM_FACTOR / (1024 * 1024))
    rec_mb = max(128, min(65536, rec_mb)) if rec_mb > 0 else 128

    total_gb = round(usage.total / (1024 ** 3), 2)
    free_gb = round(usage.free / (1024 ** 3), 2)
    msg = (
        f"路径可用，总容量 {format_bytes(usage.total)}，当前可用 {format_bytes(usage.free)}"
        f"（建议单视频上限 ≤ {rec_mb} MB）"
    )
    if same_as_default:
        msg += "；注意：该路径与默认本地下载目录相同"

    return {
        "ok": True,
        "path": str(target),
        "exists": True,
        "writable": True,
        "same_as_default": same_as_default,
        "total_bytes": int(usage.total),
        "free_bytes": int(usage.free),
        "total_gb": total_gb,
        "free_gb": free_gb,
        "recommended_max_video_mb": rec_mb,
        "message": msg,
    }


def choose_download_target(
    *,
    default_dir: Path,
    ramdisk_enabled: bool,
    ramdisk_path: str,
    ramdisk_max_video_mb: int,
    estimated_bytes: int | None,
) -> dict[str, Any]:
    """Select RAM disk or fall back to default local disk based on availability, cap, and free space."""
    if not ramdisk_enabled:
        return {
            "target_dir": default_dir,
            "use_ramdisk": False,
            "reason": "未开启内存盘优先",
            "free_bytes": None,
        }

    info = inspect_ramdisk_path(ramdisk_path, default_downloads_dir=default_dir, create_subdir=True)
    if not info["ok"]:
        return {
            "target_dir": default_dir,
            "use_ramdisk": False,
            "reason": f"内存盘不可用（{info['message']}），自动回落本地硬盘",
            "free_bytes": None,
        }

    if info["same_as_default"]:
        return {
            "target_dir": default_dir,
            "use_ramdisk": False,
            "reason": "内存盘路径与默认下载目录相同，使用默认目录",
            "free_bytes": int(info["free_bytes"]),
        }

    ram_dir = Path(info["path"])
    free_bytes = int(info["free_bytes"])
    cap_bytes = max(128, int(ramdisk_max_video_mb)) * 1024 * 1024

    if estimated_bytes is not None and estimated_bytes > 0:
        if estimated_bytes > cap_bytes:
            return {
                "target_dir": default_dir,
                "use_ramdisk": False,
                "reason": (
                    f"视频预估体积 {format_bytes(estimated_bytes)} 超过内存盘上限 "
                    f"{format_bytes(cap_bytes)}，自动回落本地硬盘"
                ),
                "free_bytes": free_bytes,
            }
        required_bytes = int(estimated_bytes * RAMDISK_MERGE_HEADROOM_FACTOR) + RAMDISK_MIN_FREE_MARGIN_BYTES
        if free_bytes < required_bytes:
            return {
                "target_dir": default_dir,
                "use_ramdisk": False,
                "reason": (
                    f"内存盘可用空间 {format_bytes(free_bytes)} 不足（预估合并峰值需约 "
                    f"{format_bytes(required_bytes)}），自动回落本地硬盘"
                ),
                "free_bytes": free_bytes,
            }
        return {
            "target_dir": ram_dir,
            "use_ramdisk": True,
            "reason": f"优先使用内存盘（预估 {format_bytes(estimated_bytes)}，可用 {format_bytes(free_bytes)}）",
            "free_bytes": free_bytes,
        }

    # Unknown size: require a sensible free-space floor before attempting RAM disk;
    # runtime disk-full detection provides a second safety net.
    unknown_floor = min(cap_bytes, 1024 * 1024 * 1024) * 2 + RAMDISK_MIN_FREE_MARGIN_BYTES
    if free_bytes < unknown_floor:
        return {
            "target_dir": default_dir,
            "use_ramdisk": False,
            "reason": (
                f"无法预估视频体积且内存盘可用空间 {format_bytes(free_bytes)} 低于安全阈值 "
                f"{format_bytes(unknown_floor)}，自动回落本地硬盘"
            ),
            "free_bytes": free_bytes,
        }

    return {
        "target_dir": ram_dir,
        "use_ramdisk": True,
        "reason": f"未获取到预估体积，尝试内存盘优先（可用 {format_bytes(free_bytes)}，若空间不足将自动回落硬盘）",
        "free_bytes": free_bytes,
    }


def check_local_disk_space(
    target_dir: Path,
    *,
    min_free_bytes: int = LOCAL_DISK_MIN_FREE_BYTES,
) -> tuple[bool, int, str]:
    """Verify default download directory has enough free disk space before starting a download."""
    probe_dir = target_dir
    try:
        probe_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        while not probe_dir.exists() and probe_dir.parent != probe_dir:
            probe_dir = probe_dir.parent
    try:
        usage = shutil.disk_usage(probe_dir)
    except OSError:
        return True, 0, ""
    free_bytes = int(usage.free)
    if free_bytes < min_free_bytes:
        msg = (
            f"本地下载目录剩余空间不足（仅剩 {format_bytes(free_bytes)}，"
            f"低于最低安全阈值 {format_bytes(min_free_bytes)}），队列已自动暂停，请清理空间后恢复"
        )
        return False, free_bytes, msg
    return True, free_bytes, ""


def move_media_to_local_disk(
    video_path: str | Path,
    *,
    default_dir: Path,
) -> str | None:
    """Evacuate cached video + cover from RAM disk to local disk so failed tasks don't clog RAM."""
    from app.core.ytdlp import find_cover_for_video

    src_video = Path(video_path)
    if not src_video.is_file():
        return None
    try:
        src_resolved = src_video.resolve()
        dst_root = default_dir.resolve()
    except OSError:
        return None
    if src_resolved.is_relative_to(dst_root):
        return None

    cover = find_cover_for_video(src_video)
    files_to_move: list[Path] = [src_video]
    if cover is not None and cover.is_file():
        files_to_move.append(cover)

    total_bytes = sum(f.stat().st_size for f in files_to_move)
    try:
        default_dir.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(dst_root)
        if int(usage.free) < total_bytes + RAMDISK_MIN_FREE_MARGIN_BYTES:
            return None
    except OSError:
        return None

    moved_pairs: list[tuple[Path, Path]] = []
    try:
        for src in files_to_move:
            dst = dst_root / src.name
            tmp_dst = dst_root / f".{src.name}.{uuid.uuid4().hex[:6]}.moving"
            shutil.copy2(src, tmp_dst)
            tmp_dst.replace(dst)
            moved_pairs.append((src, dst))
    except OSError:
        for _, dst in moved_pairs:
            try:
                if dst.exists():
                    dst.unlink()
            except OSError:
                pass
        return None

    for src, _ in moved_pairs:
        try:
            src.unlink()
        except OSError:
            pass
    return str(dst_root / src_video.name)


def cleanup_orphan_media_in_dirs(
    dirs: list[Path],
    *,
    protected_ids: set[str],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Scan download directories and remove files whose base video_id is not protected."""
    removed: list[str] = []
    freed_bytes = 0
    seen_dirs: set[Path] = set()

    for root in dirs:
        try:
            resolved_root = root.resolve()
        except OSError:
            resolved_root = root
        if resolved_root in seen_dirs or not resolved_root.is_dir():
            continue
        seen_dirs.add(resolved_root)

        try:
            entries = list(resolved_root.iterdir())
        except OSError:
            continue

        for entry in entries:
            if not entry.is_file():
                continue
            name = entry.name
            if name.startswith(".bilisync_probe_") or name.endswith(".moving"):
                continue
            base_id = name.split(".", 1)[0]
            if not base_id or base_id in protected_ids:
                continue
            try:
                size = entry.stat().st_size
                if not dry_run:
                    entry.unlink()
                removed.append(str(entry))
                freed_bytes += int(size)
            except OSError:
                pass

    return {
        "ok": True,
        "dry_run": dry_run,
        "count": len(removed),
        "freed_bytes": freed_bytes,
        "removed_files": removed,
    }
