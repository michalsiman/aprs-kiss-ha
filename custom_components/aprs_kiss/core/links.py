"""Web links in a message text: found, so the app can make them clickable (after a warning)."""

from __future__ import annotations

import re

# A bare address ("aprsota.org/KV4S", "aprs.fi") counts only with one of these endings: bots and people often
# leave out https://, but a callsign, a locator, a frequency or a file name ("app.py") must stay plain text.
_TLDS = ("com", "net", "org", "edu", "gov", "io", "info", "us", "uk", "ca", "au", "nz", "de", "fr", "nl", "ch",
         "cz", "sk", "pl", "se", "dk", "fi", "eu", "jp", "br", "mx", "ru", "ua", "co", "app", "dev", "radio")
_URL = re.compile(
    r"(?i)\b((?:https?://|www\.)[^\s<>\"']+)"
    # not after @ (an e-mail address) nor / or . (the rest of an address that is not a link, e.g. ftp://x.cz)
    r"|(?<![@\w./:-])((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:" + "|".join(_TLDS) + r")(?![\w-])"
    r"(?:/[^\s<>\"']*)?)")
_TRAILING = ".,;:!?)]}'\""


def split_links(text: str) -> list[tuple[str, str | None]]:
    """The text in pieces: (piece, None) plain, (piece, url) a link; "www.…" and a bare address with a known
    ending ("aprsota.org/KV4S") get https://. Punctuation right after a link ("see https://x.cz.") is not part
    of it; nor a closing bracket without its opening."""
    parts: list[tuple[str, str | None]] = []
    pos = 0
    for m in _URL.finditer(text or ""):
        group = 1 if m.group(1) else 2
        link = m.group(group)
        while link and link[-1] in _TRAILING and not (link[-1] == ")" and link.count("(") >= link.count(")")):
            link = link[:-1]
        if group == 1 and (len(link) < 8 or "." not in link.split("//")[-1]):
            continue
        start = m.start(group)
        if start > pos:
            parts.append((text[pos:start], None))
        url = link if link.lower().startswith(("http://", "https://")) else "https://" + link
        parts.append((link, url))
        pos = start + len(link)
    if pos < len(text or ""):
        parts.append((text[pos:], None))
    return parts
