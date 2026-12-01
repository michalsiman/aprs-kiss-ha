"""What the frame monitor may leave out: copies of the same frame heard again (from more digipeaters), the
nodes' routine broadcasts (NODES, BEACON, ID) that fill the screen on a busy packet channel, and a connected
link's acknowledgements (RR, RNR, REJ).

Works on the monitor's lines ('12:04:05 << OK1ABC>APRS,WIDE1-1* <UI>: text'), so the lines already received
can be filtered again when a switch changes. Only the standard library.
"""

from __future__ import annotations

import re

QUIET = frozenset({"NODES", "BEACON", "ID"})  # destinations of the nodes' routine broadcasts
SUPERVISORY = frozenset({"RR", "RNR", "REJ"})  # a connected link's acknowledgements: no text in them
DEDUPE_SECONDS = 30  # the same frame again within this: a copy (from another digipeater)
_SEEN_MAX = 2000

LINE = re.compile(r"^(\d\d):(\d\d):(\d\d) (<<|>>) ([A-Z0-9]+(?:-\d+)?)>([A-Z0-9]+)(-\d+)?(\S*) <([A-Z?]+)([^>]*)>(.*)$",
                  re.S)


class MonitorFilter:
    """Says which lines to show. Feed the lines in order; call reset() before filtering a list again."""

    def __init__(self, dedupe: bool = False, quiet: bool = False, hide_s: bool = False) -> None:
        self.dedupe, self.quiet, self.hide_s = dedupe, quiet, hide_s
        self._seen: dict[tuple, int] = {}

    def reset(self) -> None:
        self._seen.clear()

    def wanted(self, line: str) -> bool:
        m = LINE.match(line)
        if not m:
            return True  # APRS-IS, notes, undecodable frames: always shown
        hh, mm, ss, direction, source, dest, dest_ssid, _path, kind, detail, rest = m.groups()
        if self.quiet and dest in QUIET:
            return False
        if self.hide_s and kind in SUPERVISORY:
            return False
        # only received UI frames: a connected link's repeated I frame is worth seeing
        if not self.dedupe or direction != "<<" or kind != "UI":
            return True
        t = int(hh) * 3600 + int(mm) * 60 + int(ss)
        key = (source, dest, dest_ssid, detail, rest)  # the path left out: each copy has its own
        before = self._seen.get(key)
        if before is not None and 0 <= t - before < DEDUPE_SECONDS:
            return False
        if len(self._seen) >= _SEEN_MAX:
            self._seen.clear()
        self._seen[key] = t
        return True
