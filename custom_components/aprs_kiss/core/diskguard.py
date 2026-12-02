"""Keeping the disk from filling up: what the app writes by itself (logs, recorded tracks, received files, the BBS,
daily backups) has its limits, and stops when the disk is nearly full – an unattended station (an old PC, a
Raspberry Pi on an SD card) must not stop working one day because its disk ran out.

    low(path)        less than MIN_FREE_MB free on the disk with `path`: automatic writing pauses
    rotate(path)     a log grown past its size becomes path.1 (path.2 …), the oldest is dropped
    trim(folder)     files older than so many days, then the oldest until the folder is under its size, removed
"""

from __future__ import annotations

import logging
import shutil
import time
from collections.abc import Callable
from pathlib import Path

_LOGGER = logging.getLogger(__name__)

MIN_FREE_MB = 300  # below this nothing more is written by itself
_CHECK_EVERY = 60.0  # seconds a disk check is trusted
_cache: dict[str, tuple[float, bool]] = {}
on_low: Callable[[str], None] | None = None  # told (once in a while) that writing paused, for the app to show it
_last_told: float | None = None


def free_mb(path: Path) -> float:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free / 1_048_576
    except OSError:
        return float("inf")  # cannot tell: do not stop the station for it


def low(path: Path, now: float | None = None) -> bool:
    """Too little room on that disk for writing by itself (checked at most once a minute)."""
    global _last_told
    now = time.monotonic() if now is None else now
    key = str(Path(path).anchor or path)
    cached = _cache.get(key)
    if cached and now - cached[0] < _CHECK_EVERY:
        return cached[1]
    result = free_mb(path) < MIN_FREE_MB
    _cache[key] = (now, result)
    if result and (_last_told is None or now - _last_told > 3600):
        _last_told = now
        _LOGGER.warning("Less than %d MB free on the disk of %s: logs, tracks, received files and backups paused",
                        MIN_FREE_MB, path)
        if on_low:
            try:
                on_low(str(path))
            except Exception:  # noqa: BLE001 - only a notice
                pass
    return result


def rotate(path: Path, max_bytes: int, keep: int = 2) -> None:
    """path → path.1 → path.2 … once it is bigger than max_bytes; more than `keep` old ones are dropped."""
    path = Path(path)
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
        for n in range(keep, 0, -1):
            old = path.with_name(f"{path.name}.{n}")
            if n == keep:
                old.unlink(missing_ok=True)
            elif old.exists():
                old.replace(path.with_name(f"{path.name}.{n + 1}"))
        path.replace(path.with_name(f"{path.name}.1"))
    except OSError as err:
        _LOGGER.debug("Log %s not rotated: %s", path, err)


def trim(folder: Path, keep_days: float, max_bytes: int, now: float | None = None, pattern: str = "*") -> list[Path]:
    """Files in `folder` older than keep_days removed, then the oldest until the rest is under max_bytes."""
    now = time.time() if now is None else now
    try:
        files = sorted((p for p in Path(folder).glob(pattern) if p.is_file()), key=lambda p: p.stat().st_mtime)
    except OSError:
        return []
    gone: list[Path] = []
    total = 0
    sizes = {}
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        if keep_days and now - st.st_mtime > keep_days * 86400:
            p.unlink(missing_ok=True)
            gone.append(p)
            continue
        sizes[p] = st.st_size
        total += st.st_size
    for p in list(sizes):
        if total <= max_bytes:
            break
        p.unlink(missing_ok=True)
        total -= sizes[p]
        gone.append(p)
    return gone
