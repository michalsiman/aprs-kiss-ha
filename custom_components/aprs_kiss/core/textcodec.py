"""Text over a connected packet link: UTF-8, or the code page of an older BBS or node.

Many BBSes and nodes (FBB, DOS-era software, Czech and Slovak ones among them) send their letters with accents in
CP852 (DOS Latin 2), ISO 8859-2 or Windows-1250 rather than UTF-8. Read as UTF-8 those come out as "�". So a link
starts in UTF-8; the first text that is not valid UTF-8 picks the code page in which it reads best (the most
Central European letters, the fewest control and box-drawing characters), and the link keeps it, for what we send
too, so the other side reads our letters as well. Only the standard library.
"""

from __future__ import annotations

import unicodedata

AUTO = "auto"
SAMPLE = 2048  # bytes of text the guess may still change on
LEGACY = ("cp852", "iso8859_2", "cp1250")
# the letters with accents of Czech, Slovak, Polish, Hungarian, Slovenian, Croatian, German (the code pages' users)
LETTERS = frozenset("áäčďéěíĺľňóôöőŕřšťúůüűýžąćęłńśźżčćđÁÄČĎÉĚÍĹĽŇÓÔÖŐŔŘŠŤÚŮÜŰÝŽĄĆĘŁŃŚŹŻĐ")


def _score(text: str) -> int:
    score = 0
    for ch in text:
        if ch in LETTERS:
            score += 2 if ch.islower() else 1  # accented capitals are rarer: "č" beats "Ú" for the same byte
        elif ch in "\r\n\t" or ch.isascii():
            continue
        elif unicodedata.category(ch) in ("Cc", "Co", "Cn", "So") or "─" <= ch <= "◿":
            score -= 3  # control characters, box drawing, odd symbols: the wrong code page
        else:
            score -= 1
    return score


def guess(data: bytes) -> str:
    """The code page in which these (non-UTF-8) bytes read best; CP852 on a tie (packet's DOS heritage)."""
    return max(LEGACY, key=lambda cp: (_score(data.decode(cp, "replace")), cp == "cp852"))


class TextCodec:
    """Decodes what a link receives (a stream: a letter's UTF-8 bytes may be split between two frames) and encodes
    what we send, in the link's character set."""

    def __init__(self, charset: str = AUTO) -> None:
        self.charset = charset  # AUTO (UTF-8 until other bytes come), "utf-8" or one of LEGACY
        self._tail = b""
        self._guessed = charset == AUTO  # the code page is a guess: more text may change it
        self._sample = b""  # the text it was guessed from, up to SAMPLE bytes

    @property
    def legacy(self) -> bool:
        return self.charset in LEGACY

    def decode(self, data: bytes) -> str:
        if self.legacy:
            if self._guessed and len(self._sample) < SAMPLE:  # a short first line may have misled the guess
                self._sample += data
                self.charset = guess(self._sample)
            return data.decode(self.charset, "replace")
        data, self._tail = self._tail + data, b""
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as err:
            if err.reason == "unexpected end of data" and len(data) - err.start < 4:
                self._tail = data[err.start:]  # the rest of the letter comes in the next frame
                return data[:err.start].decode("utf-8")
            if self.charset == AUTO:
                self._sample = data
                self.charset = guess(data)
                return data.decode(self.charset, "replace")
            return data.decode("utf-8", "replace")

    def encode(self, text: str) -> bytes:
        return text.encode(self.charset if self.legacy else "utf-8", "replace")
