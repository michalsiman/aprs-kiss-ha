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


class Mailbox:
    def __init__(self, root: str | os.PathLike, call: str) -> None:
        self.dir = Path(root) / call.upper()
        for f in FOLDERS:
            (self.dir / f).mkdir(parents=True, exist_ok=True)
        self._read_file = self.dir / "read.json"
        try:
            self._read: set[str] = set(json.loads(self._read_file.read_text()))
        except (OSError, ValueError):
            self._read = set()

    def _path(self, folder: str, mid: str) -> Path:
        safe = "".join(ch for ch in mid if ch.isalnum())
        return self.dir / folder / f"{safe}.b2f"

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
        self._read.discard(mid)

    def has(self, mid: str) -> bool:
        """Received already (in the inbox or the archive)."""
        return any(self._path(f, mid).exists() for f in (INBOX, ARCHIVE))

    def is_read(self, mid: str) -> bool:
        return mid in self._read

    def mark_read(self, mid: str, read: bool = True) -> None:
        if read == (mid in self._read):
            return
        (self._read.add if read else self._read.discard)(mid)
        try:
            self._read_file.write_text(json.dumps(sorted(self._read)))
        except OSError:
            pass

    def unread(self) -> int:
        return sum(1 for p in (self.dir / INBOX).glob("*.b2f") if p.stem not in self._read)
