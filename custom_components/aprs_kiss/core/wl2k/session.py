"""The B2F exchange (Winlink's FBB B2 forwarding protocol), the client side.

After the transport is up (telnet to the CMS, later a VARA or packet connection to an RMS) the server
speaks first and ends with a prompt:

  ← [WL2K-5.0-B2FWIHJM$]          its SID: B2 means compressed messages
  ← ;PQ: 23753528                  a login challenge (when our callsign has a password)
  ← CMS via XYZ >                  the prompt
  → ;FW: OK1SIM                    whose mail we pick up
  → [APRSPacket-1.10.0-B2FHM$]     our SID
  → ;PR: 72768415                  the answer to the challenge
  → ; WL2K DE OK1SIM (JO60LJ)

Then the sides take turns, we first. In our turn we propose up to 5 messages (or FF: nothing):

  → FC EM 3B2CQJ4L0E9N 527 410 0   type, message id, size, compressed size
  → F> 3A                          end of proposals, checksum
  ← FS +                           + take it, - have it already, = later
  → SOH len title NUL offset NUL, STX len data…, EOT checksum   each accepted message

and in the other side's turn the same the other way. FF after FF – nobody has anything – ends with FQ.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from . import lzhuf
from .message import Message, encode_word, decode_word

_LOGGER = logging.getLogger(__name__)

SOH, STX, EOT = 0x01, 0x02, 0x04
MAX_PROPOSALS = 5  # per turn
BLOCK = 125  # data bytes per STX block (what Winlink Express and Pat send)
MAX_TITLE = 80
SID_CODES = "B2FHM$"

# from paclink-unix, as in Pat: the salt for the secure login answer
_SALT = bytes([
    77, 197, 101, 206, 190, 249, 93, 200, 51, 243, 93, 237, 71, 94, 239, 138, 68, 108, 70, 185, 225, 137, 217, 16,
    51, 122, 193, 48, 194, 195, 198, 175, 172, 169, 70, 84, 61, 62, 104, 186, 114, 52, 61, 168, 66, 129, 192, 208,
    187, 249, 232, 193, 41, 113, 41, 45, 240, 16, 29, 228, 208, 228, 61, 20])


class B2FError(Exception):
    """The exchange failed: the remote said so (*** …), or it broke the protocol."""


class LoginFailed(B2FError):
    pass


def secure_login_response(challenge: str, password: str) -> str:
    """The 8 digits that answer a ;PQ challenge (the password never goes over the link)."""
    s = hashlib.md5(challenge.encode() + password.encode() + _SALT).digest()
    n = ((s[3] & 0x3F) << 24) | (s[2] << 16) | (s[1] << 8) | s[0]
    return f"{n:08d}"[-8:]


def _checksum(lines: list[str]) -> int:
    total = sum(sum(line.encode("latin-1", errors="replace")) + 13 for line in lines)
    return (-total) & 0xFF


def _remote_error(line: str) -> str | None:
    """'*** Secure login failed' → 'Secure login failed'."""
    if not line.startswith("*"):
        return None
    text = line[line.rfind("*") + 1:].strip()
    return text or None


@dataclass
class Proposal:
    mid: str
    size: int
    csize: int
    code: str = "C"
    kind: str = "EM"
    title: str = ""
    data: bytes = b""  # compressed
    answer: str = "+"


@dataclass
class Stats:
    received: list[str] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)
    remote_sid: str = ""
    pending: int = 0  # messages the server announced (;PM) but did not send


Callback = Callable[..., "Awaitable[None] | None"]


async def _call(cb: Callback | None, *args) -> None:
    if cb is None:
        return
    res = cb(*args)
    if inspect.isawaitable(res):
        await res


class Session:
    """One B2F exchange as the client (we call the CMS or an RMS)."""

    def __init__(self, mycall: str, password: str = "", *, target: str = "WL2K", locator: str = "",
                 app: str = "APRSPacket", version: str = "1", timeout: float = 120.0) -> None:
        self.mycall = mycall.upper()
        self.password = password
        self.target = target.upper()
        self.locator = locator
        self.app, self.version = app.replace("-", ""), version.replace("-", ".")
        self.timeout = timeout
        self.log: list[str] = []  # the protocol lines, for the screen
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._remote_no_msgs = False

    # ── wire ──
    def _note(self, line: str) -> None:
        self.log.append(line)
        _LOGGER.debug("%s", line)

    async def _read(self, n: int) -> bytes:
        assert self._reader is not None
        return await asyncio.wait_for(self._reader.readexactly(n), self.timeout)

    async def _byte(self) -> int:
        return (await self._read(1))[0]

    async def _line(self, errors: bool = True) -> str:
        """The next non-empty line (they end with CR); a '*** …' line raises unless errors=False."""
        assert self._reader is not None
        while True:
            raw = await asyncio.wait_for(self._reader.readuntil(b"\r"), self.timeout)
            line = raw.strip(b"\r\n\x00 \t").decode("latin-1")
            if not line:
                continue
            self._note("< " + line)
            err = _remote_error(line)
            if errors and err:
                if "login" in err.lower() or "password" in err.lower():
                    raise LoginFailed(err)
                raise B2FError(err)
            return line

    async def _send(self, *lines: str) -> None:
        assert self._writer is not None
        for line in lines:
            self._note("> " + line)
        self._writer.write("".join(line + "\r" for line in lines).encode("latin-1", errors="replace"))
        await self._writer.drain()

    # ── the exchange ──
    async def exchange(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, outbox: list[Message], *,
                       on_received: Callback | None = None, on_sent: Callback | None = None,
                       have: Callable[[str], bool] | None = None, on_status: Callback | None = None) -> Stats:
        """Send what is in outbox and take what waits for us.

        on_received(message) for each message that came; on_sent(mid, rejected) for each one the remote took
        (rejected: it had it already – either way it is out of the outbox); have(mid) says we have that one
        already; on_status(text) tells what is going on.
        """
        self._reader, self._writer = reader, writer
        self._remote_no_msgs = False
        stats = Stats()
        await _call(on_status, "handshake")
        stats.remote_sid = await self._handshake()
        pending = {m.mid: m for m in outbox if m.validate() is None}
        my_turn, done = True, False
        while not done:
            if my_turn:
                done = await self._outbound(pending, stats, on_sent, on_status)
            else:
                done = await self._inbound(stats, on_received, have, on_status)
            my_turn = not my_turn
        await _call(on_status, "done")
        return stats

    async def _handshake(self) -> str:
        sid = challenge = ""
        while True:
            line = await self._line(errors=False)
            if line.startswith("[") and line.endswith("]"):
                sid = line[1:-1].rsplit("-", 1)[-1].upper()
                if "B2" not in sid:
                    raise B2FError(f"the remote does not speak B2F ({line})")
            elif line.startswith(";PQ:") or line.startswith(";PQ "):
                challenge = line[3:].lstrip(": \t").strip()
            elif line.endswith(">"):
                break
        if not sid:
            raise B2FError("no SID from the remote")
        lines = [f";FW: {self.mycall}", f"[{self.app}-{self.version}-{SID_CODES}]"]
        if challenge:
            if not self.password:
                raise LoginFailed("the server asks for the Winlink password")
            lines.append(f";PR: {secure_login_response(challenge, self.password)}")
        lines.append(f"; {self.target} DE {self.mycall}" + (f" ({self.locator})" if self.locator else ""))
        await self._send(*lines)
        return sid

    async def _outbound(self, pending: dict[str, Message], stats: Stats, on_sent: Callback | None,
                        on_status: Callback | None) -> bool:
        props = []
        for msg in pending.values():
            raw = msg.to_bytes()
            packed = lzhuf.compress(raw)
            props.append(Proposal(msg.mid, len(raw), len(packed), title=msg.subject or "No title", data=packed))
        props.sort(key=lambda p: (p.csize, p.mid))
        props = props[:MAX_PROPOSALS]
        if not props:
            if self._remote_no_msgs:
                await self._send("FQ")
                return True
            await self._send("FF")
            return False
        lines = [f"F{p.code} {p.kind} {p.mid} {p.size} {p.csize} 0" for p in props]
        await self._send(*lines, f"F> {_checksum(lines):02X}")
        while True:
            line = await self._line()
            if line.startswith("FS "):
                break
            if line.startswith(";"):
                continue
            raise B2FError(f"expected an answer to our proposals, got {line!r}")
        answers = line[3:].strip()
        i = 0
        for p in props:
            if i >= len(answers):
                raise B2FError(f"too few answers: {line!r}")
            c = answers[i]
            i += 1
            if c in "Yy+":
                p.answer = "+"
            elif c in "NnRr-":
                p.answer = "-"
            elif c in "LlHh=":
                p.answer = "="
            elif c in "Aa!":  # accepted from an offset: we start over instead
                while i < len(answers) and answers[i].isdigit():
                    i += 1
                p.answer = "+"
            else:
                raise B2FError(f"bad answer {c!r} in {line!r}")
        for p in props:
            if p.answer == "+":
                await _call(on_status, f"sending {p.mid}")
                await self._write_compressed(p)
        for p in props:
            pending.pop(p.mid, None)  # '=' defers to a later session, not the next turn of this one
            if p.answer in "+-":
                if p.answer == "+":
                    stats.sent.append(p.mid)
                await _call(on_sent, p.mid, p.answer == "-")
        return False

    async def _write_compressed(self, p: Proposal) -> None:
        assert self._writer is not None
        title = encode_word(p.title[:MAX_TITLE]).encode("ascii", errors="replace")[:200]
        head = title + b"\x00" + b"0\x00"
        out = bytearray([SOH, len(head)]) + head
        total = 0
        for k in range(0, len(p.data), BLOCK):
            chunk = p.data[k:k + BLOCK]
            out += bytes([STX, len(chunk)]) + chunk
            total += sum(chunk)
        out += bytes([EOT, (-total) & 0xFF])
        self._writer.write(bytes(out))
        await self._writer.drain()
        self._note(f"> [{p.mid}: {p.csize} B]")

    async def _inbound(self, stats: Stats, on_received: Callback | None, have: Callable[[str], bool] | None,
                       on_status: Callback | None) -> bool:
        props: list[Proposal] = []
        lines: list[str] = []
        while True:
            line = await self._line()
            if line.startswith(";PM"):
                stats.pending += 1
                continue
            if line.startswith(";"):
                continue
            head = line[:2]
            if head in ("FA", "FB", "FC", "FD"):
                lines.append(line)
                parts = line[3:].split()
                if len(parts) < 4:
                    raise B2FError(f"bad proposal {line!r}")
                try:
                    size, csize = int(parts[2]), int(parts[3])
                except ValueError:
                    raise B2FError(f"bad proposal {line!r}") from None
                if size < 0 or csize < 0:
                    raise B2FError(f"bad proposal {line!r}")
                p = Proposal(mid=parts[1], size=size, csize=csize, code=line[1], kind=parts[0])
                props.append(p)
            elif head == "FF":
                self._remote_no_msgs = True
                return False
            elif head == "FQ":
                return True
            elif head == "F>":
                try:
                    theirs = int(line[2:].strip() or "0", 16)
                except ValueError:
                    raise B2FError(f"bad proposal checksum {line!r}") from None
                if theirs != _checksum(lines):
                    raise B2FError("proposal checksum error")
                break
            else:
                raise B2FError(f"unexpected line {line!r}")
        if not props:
            self._remote_no_msgs = True
            return False
        self._remote_no_msgs = False
        seen: set[str] = set()
        for p in props:
            if p.mid in seen or p.code != "C" or p.kind not in ("EM", "CM"):
                p.answer = "="
            elif have is not None and have(p.mid):
                p.answer = "-"
            else:
                p.answer = "+"
            seen.add(p.mid)
        await self._send("FS " + "".join(p.answer for p in props))
        for p in props:
            if p.answer != "+":
                continue
            await _call(on_status, f"receiving {p.mid}")
            data = await self._read_compressed(p)
            try:
                msg = Message.from_bytes(lzhuf.decompress(data))
            except (ValueError, lzhuf.ChecksumError) as err:
                raise B2FError(f"message {p.mid} is damaged: {err}") from err
            if not msg.mid:
                msg.mid = p.mid
            stats.received.append(p.mid)
            await _call(on_received, msg)
        return False

    async def _read_compressed(self, p: Proposal) -> bytes:
        c = await self._byte()
        while c in (0x0A, 0x0D):  # a stray line end before the block
            c = await self._byte()
        if c == ord("*"):
            rest = await self._line(errors=False)
            raise B2FError(_remote_error("*" + rest) or rest)
        if c != SOH:
            raise B2FError(f"expected the start of a message, got byte {c}")
        n = await self._byte()
        head = await self._read(n)
        title, _, rest = head.partition(b"\x00")
        offset = rest.rstrip(b"\x00").decode("ascii", errors="replace")
        if offset not in ("", "0"):
            raise B2FError(f"the remote resumes {p.mid} at offset {offset}, which we did not ask for")
        p.title = decode_word(title.decode("latin-1"))
        data = bytearray()
        total = 0
        while True:
            c = await self._byte()
            if c == STX:
                n = await self._byte() or 256
                chunk = await self._read(n)
                data += chunk
                total += sum(chunk)
            elif c == EOT:
                total += await self._byte()
                if total & 0xFF:
                    raise B2FError(f"bad checksum in {p.mid}")
                if len(data) != p.csize:
                    raise B2FError(f"{p.mid}: {len(data)} bytes instead of {p.csize}")
                self._note(f"< [{p.mid}: {len(data)} B]")
                return bytes(data)
            else:
                raise B2FError(f"unexpected byte {c} in {p.mid}")
