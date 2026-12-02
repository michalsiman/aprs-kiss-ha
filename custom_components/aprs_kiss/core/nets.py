"""APRS nets listed on aprsnets.com: which are on now, how many checked in, and how to check in (one message).

The site has no public API (its robots.txt keeps programs off /api/), so its home page is read – only when the
user opens the list, kept for a while – and each net's card gives its name, state and the message that checks in.
"""

from __future__ import annotations

import html
import re
import time
import urllib.request
from dataclasses import dataclass

URL = "https://aprsnets.com/"
KEEP = 15 * 60  # seconds the list is kept before the site is asked again
_CARD = re.compile(r'<div class="net-card([^"]*)"(.*?)</li>', re.S)
_SEND = re.compile(r"Send an APRS message to ([A-Z0-9-]{1,9}):\s*([^<\"]*)", re.I)


@dataclass
class Net:
    slug: str
    name: str
    on: bool
    count: int | None
    to: str  # the callsign the check-in message goes to ("" when the card does not say)
    text: str  # the check-in message, with [your town] where the user's place goes
    when: str  # "Closes at …" / "Next opens on …", as the site words it
    about: str

    @property
    def url(self) -> str:
        return URL + self.slug


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def parse(page: str) -> list[Net]:
    nets: list[Net] = []
    for classes, body in _CARD.findall(page):
        slug = re.search(r'data-net="([^"]+)"', body)
        name = re.search(r'<a href="/[^"]*">([^<]+)</a>', body)
        if not slug or not name:
            continue
        count = re.search(r"data-count>(\d+)<", body)
        send = _SEND.search(body)
        when = re.search(r'<p class="(?:now|next)">(.*?)</p>', body, re.S)
        paras = [_text(p) for p in re.findall(r"<p(?: class=\"[^\"]*\")?>(.*?)</p>", body, re.S)]
        about = next((p for p in paras if p and not p.startswith(("Send an APRS", "See the net"))
                      and not re.match(r"^\d+ operators?$", p) and p != (_text(when.group(1)) if when else "")), "")
        nets.append(Net(slug.group(1), html.unescape(name.group(1)).strip(), "on-now" in classes or 'data-on="1"' in body,
                        int(count.group(1)) if count else None,
                        send.group(1).upper() if send else "", html.unescape(send.group(2)).strip() if send else "",
                        _text(when.group(1)) if when else "", about))
    return nets


def checkin_text(net: Net, place: str) -> str:
    """The check-in message with the user's place (a town, or the locator) in it; at most 67 characters."""
    text = re.sub(r"\[your town\]", place or "", net.text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()[:67]


_cache: tuple[float, list[Net]] | None = None


def fetch(user_agent: str, now: float | None = None) -> list[Net]:
    """The nets (kept KEEP seconds); raises OSError/ValueError when the site cannot be read."""
    global _cache
    now = time.time() if now is None else now
    if _cache and now - _cache[0] < KEEP:
        return _cache[1]
    req = urllib.request.Request(URL, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - a fixed https address
        page = resp.read(2_000_000).decode("utf-8", "replace")
    nets = parse(page)
    if not nets:
        raise ValueError("No nets found on aprsnets.com")
    _cache = (now, nets)
    return nets


def checkin_of(page: str) -> tuple[str, str] | None:
    """(callsign, message) from a net's own check-in page (its description says it)."""
    m = _SEND.search(page)
    return (m.group(1).upper(), html.unescape(m.group(2)).strip()) if m else None


def fetch_checkin(net: Net, user_agent: str) -> Net:
    """A net whose card did not say how to check in (one that is not on now): its check-in page asked."""
    if net.to:
        return net
    req = urllib.request.Request(f"{net.url}/checkin", headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - a fixed https address
        found = checkin_of(resp.read(1_000_000).decode("utf-8", "replace"))
    if found:
        net.to, net.text = found
    return net
