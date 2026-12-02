"""A Winlink message: the format that goes through B2F (Winlink's "B2 message").

  Mid: 3B2CQJ4L0E9N
  Date: 2026/11/28 10:15
  Type: Private
  From: OK1SIM
  To: OK1ABC
  To: SMTP:someone@example.com
  Subject: Hello
  Mbo: OK1SIM
  Body: 13
  File: 2048 photo.jpg
  Content-Type: text/plain; charset=ISO-8859-1
  Content-Transfer-Encoding: 8bit
  (empty line)
  the body, exactly Body bytes, CRLF
  each file, exactly its size, CRLF

Lines end with CRLF. Winlink addresses are a callsign (OK1ABC, OK1ABC@winlink.org), internet ones
are written "SMTP:addr". The date is UTC.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import os
import re
from dataclasses import dataclass, field

MAX_MID = 12
MAX_SUBJECT = 128
DATE_FORMAT = "%Y/%m/%d %H:%M"
DEFAULT_CHARSET = "ISO-8859-1"
_DATE_FORMATS = (DATE_FORMAT, "%Y.%m.%d %H:%M", "%Y-%m-%d %H:%M", "%Y%m%d%H%M%S")


def new_mid(call: str, now: dt.datetime | None = None) -> str:
    """A message id: 12 characters, unique for our callsign and the moment."""
    salt = os.urandom(8) if now is None else b""
    now = now or dt.datetime.now(dt.timezone.utc)
    digest = hashlib.md5(f"{now.isoformat()}-{call.upper()}".encode() + salt).digest()
    return base64.b32encode(digest).decode()[:MAX_MID]


def address(text: str) -> str:
    """The header form of an address: a callsign in upper case, an e-mail as SMTP:addr."""
    text = text.strip()
    if ":" in text:
        proto, _, addr = text.partition(":")
        return f"{proto.upper()}:{addr}"
    if "@" in text:
        name, _, domain = text.partition("@")
        if domain.lower() == "winlink.org":
            return name.upper()
        return f"SMTP:{text}"
    return text.upper()


def display_address(addr: str) -> str:
    """How an address reads: SMTP:x@y → x@y."""
    return addr[5:] if addr.upper().startswith("SMTP:") else addr


def encode_word(text: str) -> str:
    """A header value in ASCII: as it is when it is ASCII, otherwise a MIME encoded word (Q)."""
    if text.isascii():
        return text
    try:
        raw, charset = text.encode(DEFAULT_CHARSET), DEFAULT_CHARSET
    except UnicodeEncodeError:
        raw, charset = text.encode("utf-8"), "UTF-8"
    out = []
    for b in raw:
        ch = chr(b)
        if ch == " ":
            out.append("_")
        elif ch.isascii() and (ch.isalnum() or ch in "!*+-/"):
            out.append(ch)
        else:
            out.append(f"={b:02X}")
    return f"=?{charset}?Q?{''.join(out)}?="


_WORD = re.compile(r"=\?([^?]+)\?([QqBb])\?([^?]*)\?=")


def decode_word(text: str) -> str:
    """The inverse of encode_word(); also takes Latin-1 bytes smuggled into a str."""
    def one(m: re.Match) -> str:
        charset, kind, data = m.group(1), m.group(2).upper(), m.group(3)
        try:
            if kind == "B":
                raw = base64.b64decode(data + "=" * (-len(data) % 4))
            else:
                raw = re.sub(r"=([0-9A-Fa-f]{2})", lambda h: chr(int(h.group(1), 16)),
                             data.replace("_", " ")).encode("latin-1")
            return raw.decode(charset, errors="replace")
        except (LookupError, ValueError):
            return m.group(0)
    if "=?" in text:
        # adjacent encoded words are joined without the whitespace between them
        return _WORD.sub(one, re.sub(r"(\?=)\s+(=\?)", r"\1\2", text))
    return text


def parse_date(text: str) -> dt.datetime | None:
    text = (text or "").strip()
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt).replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
    try:  # RFC 5322, as some gateways write it
        from email.utils import parsedate_to_datetime
        d = parsedate_to_datetime(text)
        return d.replace(tzinfo=dt.timezone.utc) if d.tzinfo is None else d.astimezone(dt.timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass
class Attachment:
    name: str
    data: bytes


@dataclass
class Message:
    mid: str
    sender: str
    to: list[str]
    subject: str
    body: str
    cc: list[str] = field(default_factory=list)
    date: dt.datetime = field(default_factory=lambda: dt.datetime.now(dt.timezone.utc))
    type: str = "Private"
    mbo: str = ""
    files: list[Attachment] = field(default_factory=list)
    extra: list[tuple[str, str]] = field(default_factory=list)  # headers we keep but don't use

    @classmethod
    def new(cls, sender: str, to: list[str], subject: str, body: str, cc: list[str] | None = None,
            files: list[Attachment] | None = None) -> "Message":
        sender = sender.upper()
        return cls(mid=new_mid(sender), sender=sender, to=[address(a) for a in to if a.strip()],
                   cc=[address(a) for a in (cc or []) if a.strip()], subject=subject, body=body,
                   mbo=sender, files=list(files or []))

    def validate(self) -> str | None:
        """What is wrong with it, or None."""
        if not self.mid or len(self.mid) > MAX_MID:
            return "bad message id"
        if not (self.to or self.cc):
            return "no recipient"
        if not self.sender:
            return "no sender"
        if not self.subject.strip():
            return "empty subject"
        if len(encode_word(self.subject)) > MAX_SUBJECT:
            return "subject too long"
        if not self.body and not self.files:
            return "empty message"
        return None

    def body_bytes(self) -> tuple[bytes, str]:
        """The body with CRLF line ends, and its charset (Latin-1 when it fits, else UTF-8)."""
        text = "\r\n".join(self.body.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
        if text and not text.endswith("\r\n"):
            text += "\r\n"
        try:
            return text.encode(DEFAULT_CHARSET), DEFAULT_CHARSET
        except UnicodeEncodeError:
            return text.encode("utf-8"), "UTF-8"

    def to_bytes(self) -> bytes:
        body, charset = self.body_bytes()
        head: list[tuple[str, str]] = [("Mid", self.mid), ("Date", self.date.astimezone(dt.timezone.utc).strftime(DATE_FORMAT)),
                                       ("Type", self.type), ("From", self.sender)]
        head += [("To", a) for a in self.to]
        head += [("Cc", a) for a in self.cc]
        head += [("Subject", encode_word(self.subject)), ("Mbo", self.mbo or self.sender), ("Body", str(len(body)))]
        head += [("File", f"{len(f.data)} {encode_word(f.name)}") for f in self.files]
        head += [("Content-Type", f"text/plain; charset={charset}"), ("Content-Transfer-Encoding", "8bit")]
        head += self.extra
        out = bytearray()
        for k, v in head:
            out += f"{k}: {v}\r\n".encode("ascii", errors="replace")
        out += b"\r\n" + body
        if self.files:
            out += b"\r\n"
            for f in self.files:
                out += f.data + b"\r\n"
        return bytes(out)

    @classmethod
    def from_bytes(cls, raw: bytes) -> "Message":
        raw = raw.lstrip(b"\r\n\t ")
        crlf, lf = raw.find(b"\r\n\r\n"), raw.find(b"\n\n")
        if crlf >= 0 and (lf < 0 or crlf < lf):
            end, sep = crlf, 4
        elif lf >= 0:
            end, sep = lf, 2
        else:
            raise ValueError("no end of headers")
        headers: list[tuple[str, str]] = []
        for line in re.split(rb"\r?\n", raw[:end]):
            if not line.strip():
                continue
            if line[:1] in (b" ", b"\t") and headers:  # a folded header goes on
                k, v = headers[-1]
                headers[-1] = (k, v + " " + line.strip().decode("latin-1"))
                continue
            k, _, v = line.decode("latin-1").partition(":")
            headers.append((k.strip(), v.strip()))
        rest = raw[end + sep:]

        def get(name: str) -> list[str]:
            return [v for k, v in headers if k.lower() == name.lower()]

        charset = DEFAULT_CHARSET
        m = re.search(r"charset=\"?([\w.:-]+)", " ".join(get("Content-Type")), re.I)
        if m:
            charset = m.group(1)
        size = int((get("Body") or ["0"])[0] or 0)
        if size < 0:
            raise ValueError(f"negative body length: {size}")
        body_raw, rest = rest[:size], rest[size:]
        if rest.startswith(b"\r\n"):
            rest = rest[2:]
        elif rest.startswith(b"\n"):
            rest = rest[1:]
        try:
            body = body_raw.decode(charset)
        except (LookupError, UnicodeDecodeError):
            body = body_raw.decode("latin-1")
        files = []
        for value in get("File"):
            n, _, name = value.partition(" ")
            n = int(n) if n.isdigit() else 0
            files.append(Attachment(decode_word(name), rest[:n]))
            rest = rest[n:]
            if rest.startswith(b"\r\n"):
                rest = rest[2:]
            elif rest.startswith(b"\n"):
                rest = rest[1:]
        known = {"mid", "date", "type", "from", "to", "cc", "subject", "mbo", "body", "file",
                 "content-type", "content-transfer-encoding"}
        return cls(mid=(get("Mid") or [""])[0], sender=(get("From") or [""])[0], to=get("To"), cc=get("Cc"),
                   subject=decode_word((get("Subject") or [""])[0]), body=body.replace("\r\n", "\n"),
                   date=parse_date((get("Date") or [""])[0]) or dt.datetime.now(dt.timezone.utc),
                   type=(get("Type") or ["Private"])[0], mbo=(get("Mbo") or [""])[0], files=files,
                   extra=[(k, v) for k, v in headers if k.lower() not in known])
