"""The Winlink mailbox on disk: one MID.b2f file per message, in folders as Pat keeps them.

  <root>/<CALL>/in/       received
  <root>/<CALL>/out/      waiting to be sent
  <root>/<CALL>/sent/     sent
  <root>/<CALL>/archive/  put away
  <root>/<CALL>/read.json the received messages already read
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .message import Message

INBOX, OUTBOX, SENT, ARCHIVE = "in", "out", "sent", "archive"
FOLDERS = (INBOX, OUTBOX, SENT, ARCHIVE)


def _mid_key(mid: str) -> str:
    return "".join(ch for ch in mid if ch.isalnum())


class Mailbox:
    def __init__(self, root: str | os.PathLike, call: str) -> None:
        self.dir = Path(root) / call.upper()
        for f in FOLDERS:
            (self.dir / f).mkdir(parents=True, exist_ok=True)
        self._read_file = self.dir / "read.json"
        try:
            raw = json.loads(self._read_file.read_text(encoding="utf-8"))
            self._read: set[str] = {_mid_key(x) for x in raw if isinstance(x, str)} if isinstance(raw, list) else set()
        except (OSError, ValueError):
            self._read = set()

    def _path(self, folder: str, mid: str) -> Path:
        return self.dir / folder / f"{_mid_key(mid)}.b2f"

    def add(self, folder: str, msg: Message) -> None:
        path = self._path(folder, msg.mid)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(msg.to_bytes())
        os.replace(tmp, path)

    def messages(self, folder: str) -> list[Message]:
        """The folder's messages, the newest first; damaged files are skipped."""
        out = []
        for path in (self.dir / folder).glob("*.b2f"):
            try:
                out.append(Message.from_bytes(path.read_bytes()))
            except (OSError, ValueError):
                continue
        out.sort(key=lambda m: m.date, reverse=True)
        return out

    def get(self, folder: str, mid: str) -> Message | None:
        try:
            return Message.from_bytes(self._path(folder, mid).read_bytes())
        except (OSError, ValueError):
            return None

    def move(self, mid: str, src: str, dst: str) -> bool:
        try:
            os.replace(self._path(src, mid), self._path(dst, mid))
            return True
        except OSError:
            return False

    def delete(self, folder: str, mid: str) -> None:
        try:
            self._path(folder, mid).unlink()
        except OSError:
            pass
        self.mark_read(mid, False)

    def has(self, mid: str) -> bool:
        """Received already (in the inbox or the archive)."""
        return any(self._path(f, mid).exists() for f in (INBOX, ARCHIVE))

    def is_read(self, mid: str) -> bool:
        return _mid_key(mid) in self._read

    def _save_read(self) -> None:
        tmp = self._read_file.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(sorted(self._read)), encoding="utf-8")
            os.replace(tmp, self._read_file)
        except OSError:
            pass

    def mark_read(self, mid: str, read: bool = True) -> None:
        key = _mid_key(mid)
        if read == (key in self._read):
            return
        (self._read.add if read else self._read.discard)(key)
        self._save_read()

    def unread(self) -> int:
        return sum(1 for p in (self.dir / INBOX).glob("*.b2f") if p.stem not in self._read)
