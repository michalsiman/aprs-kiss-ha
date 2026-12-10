"""Our own weather station's data from a WXNOW.TXT file, sent as an APRS weather object.

WXNOW.TXT is what weather station programs (Cumulus, Weather Display, WeeWX's plug-ins, Meteobridge…) write for
APRS: the first line a date, the second the weather in APRS's own format, without position or time:

    Dec 10 2026 21:17
    272/010g006t069r010p030P020h61b10150

  ccc/sss   wind direction (degrees) / speed (mph)     gXXX  gust (mph)        tXXX  temperature (°F)
  rXXX      rain last hour (1/100 in)                  pXXX  last 24 h         PXXX  since midnight
  hXX       humidity (%, 00 = 100)                     bXXXXX pressure (1/10 hPa)

A field not measured is dots or spaces ('.../...g...t069'). It goes out after an object's '_' symbol as it is.
"""

from __future__ import annotations

import os
import re
import time

MAX_AGE_SECONDS = 30 * 60  # an older file: the station is not updating it, so nothing goes out (no stale weather)
MAX_LENGTH = 80
# wind direction/speed, gust and temperature first (as APRS's weather report has them); the rest optional
_DATA = re.compile(r"[0-9. ]{3}/[0-9. ]{3}g[0-9. ]{3}t(-[0-9]{2}|[0-9. ]{3})[A-Za-z0-9. \-]*")


def data(text: str) -> str | None:
    """The weather line from a WXNOW.TXT's contents ('272/010g006t069…'), or None when it has none."""
    for line in (text or "").splitlines()[:3]:
        line = line.strip()
        if _DATA.fullmatch(line):
            return line[:MAX_LENGTH].rstrip()
    return None


def read(path: str, now: float | None = None, max_age: float = MAX_AGE_SECONDS) -> str:
    """The weather line from the file. ValueError with the reason when there is none to send: the file missing
    or unreadable, older than `max_age` (the station program has stopped), or without a weather line."""
    if not path:
        raise ValueError("No weather file chosen")
    path = os.path.expanduser(path)
    try:
        age = (time.time() if now is None else now) - os.path.getmtime(path)
        with open(path, encoding="ascii", errors="replace") as fh:
            text = fh.read(1024)
    except OSError as err:
        raise ValueError(f"Weather file not readable: {err.strerror or err}") from err
    if age > max_age:
        raise ValueError(f"Weather file not updated for {int(age // 60)} min")
    line = data(text)
    if line is None:
        raise ValueError("No APRS weather line in the file")
    return line
