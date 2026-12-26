"""Cross-platform disk and process telemetry without mandatory system services."""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def _windows_max_path() -> int | None:
    if os.name != "nt":
        return None
    import ctypes

    # Check the running process, since the registry alone cannot establish support.
    enabled = getattr(ctypes.WinDLL("ntdll"), "RtlAreLongPathsEnabled", None)
    if enabled is not None:
        enabled.restype = ctypes.c_ubyte
        if enabled():
            return None
    return 260


WINDOWS_MAX_PATH = _windows_max_path()


def preflight_path(path: Path, option: str) -> None:
    if WINDOWS_MAX_PATH is None:
        return
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\?\\"):
        return
    units = len(absolute.encode("utf-16-le", errors="surrogatepass")) // 2
    if units >= WINDOWS_MAX_PATH:
        raise ValueError(
            f"Windows write path too long ({units} UTF-16 units, maximum {WINDOWS_MAX_PATH - 1}). "
            f"Use a shorter directory for {option}."
        )


def process_rss_bytes() -> int | None:
    try:
        import psutil

        return int(psutil.Process(os.getpid()).memory_info().rss)
    except (ImportError, OSError):
        return None


def disk_snapshot(path: Path) -> dict[str, int]:
    path = Path(path)
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    return {"total_bytes": usage.total, "used_bytes": usage.used, "free_bytes": usage.free}


def preflight_disk(
    output_root: Path,
    planned_uncompressed_bytes: int,
    minimum_free_gib: float,
    safety_factor: float = 1.3,
) -> dict[str, int | float]:
    if minimum_free_gib < 0:
        raise ValueError("minimum_free_gib cannot be negative")
    snapshot = disk_snapshot(output_root)
    required = max(
        int(minimum_free_gib * 1024**3), int(planned_uncompressed_bytes * safety_factor)
    )
    if snapshot["free_bytes"] < required:
        raise RuntimeError(
            f"Insufficient disk: free={snapshot['free_bytes']} required={required} bytes"
        )
    return {**snapshot, "required_free_bytes": required, "safety_factor": safety_factor}
