"""Message templates: the user's own texts, put into any field where a message is written.

One list for the whole app (Settings › Message templates, or "Manage templates…" under any template button), one
template per line. Variables in braces are filled in when the template is picked:

    {me}        my callsign with SSID              {call}  the other station (the one written to), "…" unknown
    {grid}      my locator (6 characters)          {dist}  the distance to the other station, when both are known
    {time}      my local time, 14:05               {utc}   UTC time, 1305z
    {date}      today, 2026-12-03                  {greeting}  GM / GA / GE by my local time

{remote} is the same as {call} (the terminal's quick texts had it). An unknown name stays as written.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

DEFAULTS = ("73 de {me}", "QSL, tnx {call}, 73", "QRV from {grid}", "QRT, 73 de {me}")
VARIABLES = ("me", "call", "grid", "dist", "time", "utc", "date", "greeting")
_VAR = re.compile(r"\{([a-z]+)\}")


def parse(text: str | None) -> list[str]:
    """The templates kept in the settings (one per line), blank lines left out."""
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def templates(saved: str | None, terminal_texts: str | None = None) -> list[str]:
    """The user's templates; before the list was ever saved, the terminal's old quick texts and the defaults.
    A list emptied on purpose is kept as a bare newline (no defaults then)."""
    if saved:
        return parse(saved)
    out: list[str] = []
    for line in parse(terminal_texts) + list(DEFAULTS):
        if line not in out:
            out.append(line)
    return out


def greeting(hour: int) -> str:
    return "GM" if 4 <= hour < 12 else "GA" if 12 <= hour < 18 else "GE"


def context(me: str, call: str | None = None, grid: str | None = None, dist: str | None = None,
            now: float | None = None) -> dict[str, str]:
    now = time.time() if now is None else now
    local, utc = time.localtime(now), time.gmtime(now)
    return {
        "me": me, "call": call or "…", "remote": call or "…", "grid": grid or "…", "dist": dist or "…",
        "time": time.strftime("%H:%M", local), "utc": time.strftime("%H%Mz", utc),
        "date": time.strftime("%Y-%m-%d", local), "greeting": greeting(local.tm_hour),
    }


def fill(template: str, values: dict[str, str] | Callable[[str], str | None]) -> str:
    """The template with its variables filled in; an unknown {name} stays as it is."""
    get = values.get if isinstance(values, dict) else values

    def one(m: re.Match) -> str:
        value = get(m.group(1))
        return m.group(0) if value is None else str(value)

    return _VAR.sub(one, template)
