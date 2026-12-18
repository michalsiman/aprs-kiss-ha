"""A backup of everything the app keeps (settings, history, messages, BBS, Winlink, routes…) in one zip, and its restore.

The zip holds the data folder as it is, with a small manifest (aprs-kiss-backup.json) that says it is ours. Left out:
the app's own log, the window's place on this computer's screens, temporary files, what a backup or restore leaves
behind, and the offline maps unless asked for (they can be large and are downloaded again). A restore is staged first (restore-pending.zip) and applied when the
app starts again, before anything reads the folder: nothing running can then write an old file over a restored one.
The files the backup replaces are kept in before-restore.zip.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import platform
import re
import shutil
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

MANIFEST = "aprs-kiss-backup.json"
PENDING = "restore-pending.zip"
BEFORE = "before-restore.zip"
PREFIX = "aprs-kiss-backup-"
NAME_RE = re.compile(r"^aprs-kiss-backup-\d{4}-\d{2}-\d{2}-\d{4}(?:-\d+)?\.zip$")
MAPS = "maps"
_SKIP_FILES = {MANIFEST, PENDING, BEFORE, "update.json", "window.json"}  # window.json: this computer's screens
_SKIP_SUFFIXES = (".tmp", ".part", ".lock")


class BackupError(ValueError):
    """Not a backup of this app, or a broken one."""


def _skipped(rel: PurePosixPath, maps: bool) -> bool:
    name = rel.name
    if rel.parts[0] == MAPS and not maps:
        return True
    if len(rel.parts) == 1 and (name in _SKIP_FILES or name.startswith("app.log")):
        return True
    return name.endswith(_SKIP_SUFFIXES) or rel.parts[0] == "__pycache__"


def files(folder: Path, maps: bool = False, exclude: Path | None = None) -> list[tuple[Path, str]]:
    """(file, its name in the zip) for everything that goes into a backup."""
    out = []
    skip_dir = exclude.resolve() if exclude else None
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if skip_dir and (skip_dir == path.resolve().parent or skip_dir in path.resolve().parents):
            continue  # the backups themselves, when they are kept inside the data folder
        rel = PurePosixPath(path.relative_to(folder).as_posix())
        if not _skipped(rel, maps):
            out.append((path, str(rel)))
    return out


def make(folder: Path, out: io.BufferedIOBase | Path, version: str, maps: bool = False,
         exclude: Path | None = None, now: dt.datetime | None = None) -> dict[str, Any]:
    """Write the backup zip into `out` (a path or an open binary file); returns its manifest."""
    now = now or dt.datetime.now().astimezone()
    items = files(folder, maps, exclude)
    manifest = {"app": "aprs-kiss", "version": version, "created": now.isoformat(timespec="seconds"),
                "platform": platform.system() or "?", "files": len(items), "maps": maps}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
        for path, name in items:
            try:
                z.write(path, name)
            except OSError:  # a file that vanished meanwhile (a log rotated)
                continue
    return manifest


def make_bytes(folder: Path, version: str, maps: bool = False) -> tuple[bytes, dict[str, Any]]:
    buf = io.BytesIO()
    manifest = make(folder, buf, version, maps)
    return buf.getvalue(), manifest


def file_name(now: dt.datetime | None = None) -> str:
    return f"{PREFIX}{(now or dt.datetime.now()).strftime('%Y-%m-%d-%H%M')}.zip"


def write(folder: Path, dest: Path, version: str, maps: bool = False, now: dt.datetime | None = None) -> Path:
    """A new backup file in the folder `dest` (written whole, then renamed: never half a backup)."""
    dest.mkdir(parents=True, exist_ok=True)
    name = file_name(now)
    path = dest / name
    n = 1
    while path.exists():
        n += 1
        path = dest / name.replace(".zip", f"-{n}.zip")
    tmp = path.with_suffix(".part")
    try:
        make(folder, tmp, version, maps, exclude=dest, now=now)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def backups(dest: Path) -> list[Path]:
    """The app's backups in a folder, newest first."""
    try:
        found = [p for p in dest.iterdir() if p.is_file() and NAME_RE.match(p.name)]
    except OSError:
        return []
    return sorted(found, key=lambda p: (p.stat().st_mtime, p.name), reverse=True)


def last_time(dest: Path) -> float | None:
    found = backups(dest)
    return found[0].stat().st_mtime if found else None


def due(dest: Path, now: float, hours: float = 24) -> bool:
    last = last_time(dest)
    return last is None or now - last >= hours * 3600 - 60


def prune(dest: Path, keep: int) -> list[Path]:
    """Only the newest `keep` backups stay (0 = all of them)."""
    if keep <= 0:
        return []
    gone = backups(dest)[keep:]
    for p in gone:
        p.unlink(missing_ok=True)
    return gone


def inspect(source: Path | bytes) -> dict[str, Any]:
    """The manifest of a backup; raises BackupError when it is not one, or has names that would escape the folder."""
    try:
        z = zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else source)
    except (zipfile.BadZipFile, OSError) as err:
        raise BackupError(f"Not a zip file: {err}") from None
    with z:
        try:
            manifest = json.loads(z.read(MANIFEST))
        except (KeyError, ValueError):
            raise BackupError("Not a backup of APRS & Packet") from None
        if not isinstance(manifest, dict) or manifest.get("app") != "aprs-kiss":
            raise BackupError("Not a backup of APRS & Packet")
        for name in z.namelist():
            p = PurePosixPath(name)
            if p.is_absolute() or ".." in p.parts or "\\" in name or (p.parts and ":" in p.parts[0]):
                raise BackupError(f"A broken backup: {name}")
        bad = z.testzip()
        if bad:
            raise BackupError(f"A broken backup: {bad}")
        manifest["size"] = sum(i.file_size for i in z.infolist())
    return manifest


def stage(folder: Path, source: Path | bytes) -> dict[str, Any]:
    """The backup checked and put aside, to be restored when the app starts again."""
    manifest = inspect(source)
    target = folder / PENDING
    tmp = target.with_suffix(".part")
    if isinstance(source, bytes):
        tmp.write_bytes(source)
    else:
        shutil.copyfile(source, tmp)
    tmp.replace(target)
    return manifest


def stage_reset(folder: Path, version: str) -> dict[str, Any]:
    """Everything erased at the next start, as if the app were new (Settings › Backup › Erase everything): an empty
    backup put aside to be restored. Restoring keeps what it replaces in before-restore.zip, and the offline maps."""
    buf = io.BytesIO()
    manifest = {"app": "aprs-kiss", "version": version,
                "created": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "platform": platform.system() or "?", "files": 0, "maps": False, "reset": True}
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
    return stage(folder, buf.getvalue())


def pending(folder: Path) -> bool:
    return (folder / PENDING).is_file()


def cancel(folder: Path) -> None:
    (folder / PENDING).unlink(missing_ok=True)


def apply_pending(folder: Path) -> dict[str, Any] | None:
    """At the start, before anything reads the folder: a staged backup replaces the data.

    What it replaces is zipped into before-restore.zip first. The offline maps stay unless the backup has its own.
    Returns the backup's manifest, or None when nothing was waiting (or it turned out broken: then it is dropped).
    """
    source = folder / PENDING
    if not source.is_file():
        return None
    try:
        manifest = inspect(source)
    except BackupError:
        source.unlink(missing_ok=True)
        raise
    maps = bool(manifest.get("maps"))
    tmp = folder / (BEFORE + ".part")
    make(folder, tmp, "before-restore", maps=maps)
    tmp.replace(folder / BEFORE)
    for path, _name in files(folder, maps):
        path.unlink(missing_ok=True)
    with zipfile.ZipFile(source) as z:
        for info in z.infolist():
            if info.filename == MANIFEST or info.is_dir():
                continue
            target = folder.joinpath(*PurePosixPath(info.filename).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
    source.unlink(missing_ok=True)
    return manifest
