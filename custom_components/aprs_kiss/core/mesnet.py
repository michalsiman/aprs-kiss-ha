"""MesNet: keyboard chat over the air, compatible with HAM Radio Control by IA5KRO (its MesNet digital mode).

Follows the MesNet protocol specification 1.0 by IA5KRO Alessandro (CC BY 4.0,
https://github.com/ia5krohrc/mesnet-protocol), first written from his technical manual; none of HAM Radio Control's
code. Every MesNet frame is an ordinary AX.25 UI frame (PID F0) whose information field starts with 0x1E,
then a type letter and its payload; at 1200 Bd (AFSK 1200/2200 Hz, FM) and 300 Bd (AFSK 1600/1800 Hz, HF SSB) any
KISS TNC sends and receives them. (Its robust 4-FSK 62 Bd mode needs its own modem: not through a TNC.)

  M  message     id · flags (bit 0 raw DEFLATE, bit 1 ACK wanted) · UTF-8 text      to a callsign, a group or CQ
  A  ack         id [· SNR report · flags]                                          to the sender
  P  presence    text with the locator ("JN69 QRV MesNet")                          to CQ
  Q  file offer  file id · blocks(2) · size(4) · flags · name · 0 · MIME             we decline: R code 0
  R  answer      file id · code (0 declined, 1 accepted, 2 waiting)
  (F, D, K, X: file transfer, not done here)

A direct message is repeated until acknowledged, three times at most (7–9 s apart at 1200 Bd, 14–16 s at 300 Bd);
a message heard again within 10 minutes is acknowledged but not shown twice. Messages to CQ or a group are not
acknowledged. A station is the same whatever its SSID (OK1SIM-7 gets what is sent to OK1SIM). Emoji travel as short
ASCII codes (":)", "<3", ":+1:").

An independent implementation, not developed or endorsed by IA5KRO; compatibility with HAM Radio Control "as is",
without any guarantee (agreed with the author, 6 Dec 2026). Our acks never carry the flags byte: its bit 0 says
"robust modes supported", which we are not. Unknown flags and extra bytes at the end of a frame are ignored.
"""

from __future__ import annotations

import asyncio
import random
import re
import time
import zlib
from collections.abc import Awaitable, Callable
from typing import Any

from .ax25 import Address, Frame

MARK = 0x1E
PID = 0xF0
MAX_BODY = 250  # type, id, flags and text: one frame
TRIES = 3
DUPLICATE_SECONDS = 600
ROUTE_SECONDS = 1800  # replies go through the digipeater a station was heard through, this long
LOCATOR_SECONDS = 600  # our locator goes with a transmission at most this often
KEEP_MESSAGES = 1000
KEEP_HEARD = 200
GROUP = re.compile(r"^[A-Z0-9]{1,6}$")
_LOCATOR = re.compile(r"\b([A-R]{2}\d{2}(?:[A-X]{2})?)\b", re.IGNORECASE)

# emoji ⇄ the ASCII codes MesNet sends (HAM Radio Control's table, the codes being the protocol)
EMOJI = (("🙂", ":)"), ("😀", ":D"), ("😉", ";)"), ("😛", ":P"), ("🙁", ":("), ("😮", ":O"), ("😢", ":'("),
         ("😂", ":lol:"), ("🤣", ":rofl:"), ("😊", ":blush:"), ("😍", ":love:"), ("🥰", ":adore:"), ("😘", ":kiss:"),
         ("😇", ":angel:"), ("😎", ":cool:"), ("🤩", ":wow:"), ("🥳", ":party:"), ("🤗", ":hug:"), ("🤔", ":think:"),
         ("😅", ":sweat:"), ("😬", ":oops:"), ("🙄", ":eyes:"), ("😜", ":crazy:"), ("😋", ":yum:"), ("🤓", ":nerd:"),
         ("😴", ":zzz:"), ("😱", ":omg:"), ("🥶", ":cold:"), ("🥵", ":hot:"), ("🤧", ":sneeze:"), ("😷", ":mask:"),
         ("🤠", ":cowboy:"), ("👍", ":+1:"), ("👎", ":-1:"), ("👏", ":clap:"), ("🙏", ":pray:"), ("👋", ":wave:"),
         ("🤝", ":shake:"), ("✌️", ":v:"), ("👌", ":ok:"), ("💪", ":strong:"), ("🤞", ":luck:"), ("🙌", ":yay:"),
         ("☝️", ":one:"), ("👀", ":look:"), ("👂", ":ear:"), ("❤️", "<3"), ("🧡", ":orange:"), ("💛", ":yellow:"),
         ("💚", ":green:"), ("💙", ":blue:"), ("💜", ":purple:"), ("💕", ":hearts:"), ("⭐", ":star:"),
         ("✨", ":sparkle:"), ("🔥", ":fire:"))
_TO_EMOJI = {code: emo for emo, code in EMOJI}
_CODES = re.compile("|".join(re.escape(c) for c in sorted(_TO_EMOJI, key=len, reverse=True)))


def emoji_encode(text: str) -> str:
    for emo, code in EMOJI:
        text = text.replace(emo, code)
        if emo.endswith("️"):
            text = text.replace(emo[:-1], code)
    return text


def emoji_decode(text: str) -> str:
    return _CODES.sub(lambda m: _TO_EMOJI[m.group(0)], text)


def base(call: str) -> str:
    return str(call or "").upper().split("-")[0]


def is_mesnet(frame: Frame) -> bool:
    return frame.is_ui and frame.pid == PID and len(frame.info) >= 2 and frame.info[0] == MARK


def deflate(data: bytes) -> bytes:
    """Raw DEFLATE (no zlib header). zlib.compress takes wbits only from Python 3.11."""
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush()


def message_body(msg_id: int, text: str, ack: bool) -> bytes:
    """An M payload (after 0x1E): compressed when that makes it shorter. ValueError when it does not fit a frame."""
    raw = text.encode("utf-8")
    packed = deflate(raw) if len(raw) >= 60 else b""
    zipped = bool(packed) and len(packed) < len(raw) * 0.9
    data = packed if zipped else raw
    body = bytes([ord("M"), msg_id & 255, (1 if zipped else 0) | (2 if ack else 0)]) + data
    if len(body) > MAX_BODY:
        raise ValueError("Too long for one MesNet frame")
    return body


def parse(info: bytes) -> dict[str, Any] | None:
    """A MesNet information field (with its 0x1E) as {"type", …}; None when it is not one or is broken."""
    if len(info) < 2 or info[0] != MARK:
        return None
    kind, b = chr(info[1]), info[2:]
    try:
        if kind == "M" and len(b) >= 2:
            data = b[2:]
            if b[1] & 1:
                data = zlib.decompress(data, -15)
            return {"type": "M", "id": b[0], "ack": bool(b[1] & 2), "text": data.decode("utf-8", "replace")}
        if kind == "A" and len(b) >= 1:
            report = (b[1] - 256 if b[1] > 127 else b[1]) if len(b) >= 2 else None
            return {"type": "A", "id": b[0], "report": report}
        if kind == "P":
            text = b.decode("utf-8", "replace").strip()
            m = _LOCATOR.search(text)
            return {"type": "P", "text": text, "locator": m.group(1).upper() if m else None}
        if kind in ("Q", "F") and len(b) >= 8:
            name, _, mime = b[8:].partition(b"\x00")
            return {"type": kind, "file": b[0], "size": int.from_bytes(b[3:7], "big"),
                    "name": name.decode("utf-8", "replace"), "mime": mime.decode("ascii", "replace")}
        if kind in ("R", "X", "D", "K") and len(b) >= 1:
            return {"type": kind, "file": b[0]}
    except (zlib.error, ValueError):
        return None
    return {"type": kind} if kind.isalpha() else None


class MesNet:
    """The chat: messages in and out (with their state), the stations heard, the groups we are in."""

    def __init__(self, me: Callable[[], Address], send: Callable[[bytes], Awaitable[None]],
                 locator: Callable[[], str | None], on_change: Callable[[str, dict[str, Any]], None],
                 baud: Callable[[], int] = lambda: 1200, blocked: Callable[[str], bool] = lambda _call: False,
                 via: Callable[[], list[Address]] = list) -> None:
        self._via = via
        self._me, self._send, self._locator, self._on_change, self._baud = me, send, locator, on_change, baud
        self._blocked = blocked  # stations whose messages the user does not want
        self.messages: list[dict[str, Any]] = []
        self.heard: dict[str, dict[str, Any]] = {}  # by base callsign
        self.groups: list[str] = []
        self.unread: dict[str, int] = {}  # by chat ("CQ", a group, a base callsign)
        self.counter = 0
        self.routes: dict[str, tuple[str, float]] = {}  # base callsign → (digipeater, when heard through it)
        self._last_locator = 0.0
        self._tasks: set[asyncio.Task] = set()

    # ─── state ──────────────────────────────────────────────────────────

    def state(self) -> dict[str, Any]:
        return {"messages": self.messages[-KEEP_MESSAGES:], "heard": list(self.heard.values())[-KEEP_HEARD:],
                "groups": self.groups, "unread": self.unread, "counter": self.counter}

    def load(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        self.messages = [m for m in data.get("messages") or [] if isinstance(m, dict)]
        for m in self.messages:  # cut short by a stop: not to be repeated now
            if m.get("state") == "sent":
                m["state"] = "failed"
        self.heard = {base(h["call"]): h for h in data.get("heard") or [] if isinstance(h, dict) and h.get("call")}
        self.groups = [g for g in data.get("groups") or [] if isinstance(g, str) and GROUP.match(g)]
        self.unread = {k: int(v) for k, v in (data.get("unread") or {}).items() if isinstance(v, int)}
        self.counter = int(data.get("counter") or 0) & 255

    def chat_of(self, m: dict[str, Any]) -> str:
        """The chat a message belongs to: CQ, a group, or the other station (base callsign)."""
        to = m["to"].upper()
        if to == "CQ" or (to in self.groups and base(to) != base(str(self._me()))):
            return to
        return base(m["from"] if m["dir"] == "in" else m["to"])

    def chats(self) -> list[dict[str, Any]]:
        """The chats, the latest first: {"chat", "last", "time", "unread"}; CQ always there."""
        out: dict[str, dict[str, Any]] = {"CQ": {"chat": "CQ", "last": None, "time": 0, "unread": 0}}
        for g in self.groups:
            out.setdefault(g, {"chat": g, "last": None, "time": 0, "unread": 0})
        for m in self.messages:
            c = self.chat_of(m)
            out[c] = {"chat": c, "last": m, "time": m["time"], "unread": self.unread.get(c, 0)}
        return sorted(out.values(), key=lambda c: (c["chat"] != "CQ", -c["time"]))

    def read(self, chat: str) -> None:
        if self.unread.pop(chat, None):
            self._changed("read", {"chat": chat})

    def join(self, group: str) -> str:
        group = group.strip().upper()
        if not GROUP.match(group) or group == "CQ":
            raise ValueError("A group: 1–6 letters or digits")
        if group not in self.groups:
            self.groups.append(group)
            self._changed("groups", {})
        return group

    def leave(self, group: str) -> None:
        if group in self.groups:
            self.groups.remove(group)
            self._changed("groups", {})

    def delete_chat(self, chat: str) -> int:
        keep = [m for m in self.messages if self.chat_of(m) != chat]
        gone = len(self.messages) - len(keep)
        self.messages = keep
        self.unread.pop(chat, None)
        self._changed("deleted", {"chat": chat})
        return gone

    def _changed(self, kind: str, data: dict[str, Any]) -> None:
        self._on_change(kind, data)

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()

    # ─── receiving ──────────────────────────────────────────────────────

    def handle(self, frame: Frame, now: float | None = None) -> bool:
        """A frame heard: True when it was MesNet (then nothing else should take it)."""
        if not is_mesnet(frame):
            return False
        now = time.time() if now is None else now
        me = str(self._me())
        sender = str(frame.source)
        if base(sender) == base(me):
            return True  # our own, heard back
        p = parse(frame.info)
        if p is None:
            return True
        to = str(frame.destination).upper()
        for_me = base(to) == base(me)
        digis = [str(d) for d in frame.path if d.repeated]
        if for_me and digis:
            self.routes[base(sender)] = (digis[-1], now)
        elif for_me:
            self.routes.pop(base(sender), None)
        h = self.heard.get(base(sender)) or {"call": sender, "count": 0, "first": now}
        h.update(call=sender, count=h.get("count", 0) + 1, last=now, via=",".join(digis))
        if p["type"] == "P" and p.get("locator"):
            h["locator"] = p["locator"]
        if p["type"] == "P":
            h["presence"] = p["text"]
        self.heard.pop(base(sender), None)
        self.heard[base(sender)] = h
        while len(self.heard) > KEEP_HEARD:
            self.heard.pop(next(iter(self.heard)))
        if not h.get("locator") and not h.get("located"):
            h["located"] = True  # a new station: our locator goes with the next transmission (once)
            self._last_locator = 0.0
        if p["type"] in ("M", "Q") and self._blocked(sender):
            pass  # not shown, not answered
        elif p["type"] == "M":
            self._message_in(p, sender, to, for_me, now)
        elif p["type"] == "A" and for_me:
            self._ack_in(p, sender, now)
        elif p["type"] == "Q" and for_me:
            self._file_offer(p, sender, now)
        self._changed("heard", {"call": sender})
        return True

    def _message_in(self, p: dict[str, Any], sender: str, to: str, for_me: bool, now: float) -> None:
        group = to == "CQ" or to in self.groups
        if not for_me and not group:
            return  # someone else's conversation
        if for_me and p["ack"]:
            self._spawn(self._send_info(sender, bytes([ord("A"), p["id"]])))
        text = emoji_decode(p["text"])
        for m in reversed(self.messages):
            if now - m["time"] > DUPLICATE_SECONDS:
                break
            if m["dir"] == "in" and m["from"] == sender and m.get("id") == p["id"] and m["text"] == text:
                return  # a repetition (our ack got lost)
        m = {"dir": "in", "from": sender, "to": to, "text": text, "time": now, "id": p["id"]}
        self.messages.append(m)
        del self.messages[:-KEEP_MESSAGES]
        chat = self.chat_of(m)
        self.unread[chat] = self.unread.get(chat, 0) + 1
        self._changed("message", {"message": m, "chat": chat, "mention": "@" + base(str(self._me())) in text.upper()})

    def _ack_in(self, p: dict[str, Any], sender: str, now: float) -> None:
        for m in reversed(self.messages):
            if (m["dir"] == "out" and m.get("id") == p["id"] and base(m["to"]) == base(sender)
                    and m.get("state") in ("sent", "failed")):
                m["state"], m["acked"] = "acked", now
                if p.get("report") is not None:
                    m["report"] = p["report"]
                self._changed("acked", {"message": m})
                return

    def _file_offer(self, p: dict[str, Any], sender: str, now: float) -> None:
        """Files are not done here: declined at once (so the sender is not kept waiting), and said in the chat."""
        self._spawn(self._send_info(sender, bytes([ord("R"), p["file"], 0])))
        m = {"dir": "in", "from": sender, "to": str(self._me()), "time": now, "file": p.get("name") or "?",
             "size": p.get("size"), "text": ""}
        self.messages.append(m)
        chat = self.chat_of(m)
        self.unread[chat] = self.unread.get(chat, 0) + 1
        self._changed("message", {"message": m, "chat": chat, "mention": False})

    # ─── sending ────────────────────────────────────────────────────────

    def _path(self, to: str) -> list[Address]:
        if path := self._via():
            return path
        route = self.routes.get(base(to))
        if route and time.time() - route[1] < ROUTE_SECONDS:
            return [Address.parse(route[0].rstrip("*"))]
        return []

    def _frame(self, to: str, body: bytes) -> bytes:
        dest = to if "-" in to else to[:6]
        return Frame(Address.parse(dest), self._me(), self._path(to), bytes([MARK]) + body).encode()

    async def _send_info(self, to: str, body: bytes) -> None:
        frames = [self._frame(to, body)]
        loc = self._locator()
        if loc and time.time() - self._last_locator >= LOCATOR_SECONDS:
            frames.append(self._frame("CQ", b"P" + loc.encode()))
            self._last_locator = time.time()
        for raw in frames:
            await self._send(raw)

    async def send_text(self, to: str, text: str) -> dict[str, Any]:
        """A message to a station (acknowledged, repeated until then), a group or CQ. Raises ValueError,
        TransmitRefused or ConnectionError when it cannot go."""
        to = to.strip().upper()
        text = emoji_encode(text.strip())
        if not text:
            raise ValueError("Nothing to send")
        group = to == "CQ" or to in self.groups
        if not group:
            Address.parse(to)  # ValueError for a bad callsign
        self.counter = (self.counter + 1) & 255
        body = message_body(self.counter, text, ack=not group)
        m = {"dir": "out", "from": str(self._me()), "to": to, "text": emoji_decode(text), "time": time.time(),
             "id": self.counter, "state": "group" if group else "sent", "tries": 1}
        await self._send_info(to, body)
        self.messages.append(m)
        del self.messages[:-KEEP_MESSAGES]
        self._changed("message", {"message": m, "chat": self.chat_of(m), "mention": False})
        if not group:
            self._spawn(self._repeat(m, body))
        return m

    def _wait(self) -> float:
        if self._baud() >= 1200:
            return 7.0 + random.random() * 2.0
        return 14.0 + random.random() * 2.0

    async def _repeat(self, m: dict[str, Any], body: bytes) -> None:
        while True:
            await asyncio.sleep(self._wait())
            if m.get("state") != "sent":
                return
            if m["tries"] >= TRIES:
                m["state"] = "failed"
                self._changed("failed", {"message": m})
                return
            m["tries"] += 1
            try:
                await self._send_info(m["to"], body)
            except Exception:  # noqa: BLE001 - TX off or the TNC gone: the next try or failed
                pass
            self._changed("retry", {"message": m})

    async def resend(self, m: dict[str, Any]) -> None:
        """A message that failed, sent again with the same id (the other side shows it once)."""
        if m.get("dir") != "out" or m.get("state") != "failed":
            return
        body = message_body(m["id"], emoji_encode(m["text"]), ack=True)
        await self._send_info(m["to"], body)
        m["state"], m["tries"] = "sent", 1
        self._changed("retry", {"message": m})
        self._spawn(self._repeat(m, body))

    async def announce(self, text: str = "QRV MesNet") -> None:
        """A presence frame to CQ: our locator and a short text."""
        loc = self._locator() or ""
        await self._send(self._frame("CQ", b"P" + f"{loc} {text}".strip()[:50].encode()))
        self._last_locator = time.time()
