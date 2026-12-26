"""US aircraft (N-numbers) by their ICAO (Mode S) address: the registration worked out from the address, and the
make, model and kind from the FAA's registry. Used by adsb.py when a receiver sends only the address (the
original dump1090 sends no registration, type or category).

The registration needs no data: the FAA hands out the addresses A00001…ADF7C7 to N1…N99999 in order, so one gives
the other. The make and model come from a table built out of the FAA's Releasable Aircraft Database
(tools/build_faa_aircraft.py → faa_aircraft.bin.gz next to this file; US government data, public domain; only the
aircraft and their models, nothing about their owners). Read once, when first asked.

The table: gzip of the line "FAA1", a JSON line {"date": …, "models": [[make, model, type], …]} and then, for each
address from A00001 on, 3 bytes (big-endian): 1 + its model's place in that list, or 0 when not registered.
type: the FAA's TYPE AIRCRAFT – 1 glider, 2 balloon, 3 blimp, 4/5 fixed wing, 6 rotorcraft, 7 weight-shift,
8 powered parachute, 9 gyroplane, H hybrid lift, O other.
"""

from __future__ import annotations

import gzip
import json
import pathlib
import threading

FIRST, LAST = 0xA00001, 0xADF7C7  # the US block of ICAO addresses: N1 … N99999
COUNT = LAST - FIRST + 1
BUNDLED = pathlib.Path(__file__).with_name("faa_aircraft.bin.gz")
MAGIC = b"FAA1"
KINDS = {"1": "glider", "2": "balloon", "3": "balloon", "6": "helicopter", "9": "helicopter"}

LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # no I or O
DIGITS = "0123456789"
SUFFIX = 1 + len(LETTERS) * (1 + len(LETTERS))  # nothing, one letter or two letters after the digits: 601
BUCKET4 = 1 + len(LETTERS) + len(DIGITS)  # the 5th character: none, a letter or a digit
BUCKET3 = len(DIGITS) * BUCKET4 + SUFFIX
BUCKET2 = len(DIGITS) * BUCKET3 + SUFFIX
BUCKET1 = len(DIGITS) * BUCKET2 + SUFFIX


def _suffix(offset: int) -> str:
    if offset == 0:
        return ""
    first, rest = divmod(offset - 1, len(LETTERS) + 1)
    return LETTERS[first] + (LETTERS[rest - 1] if rest else "")


def n_number(hexid: str) -> str:
    """The N-number of a US ICAO address ("a00001" → "N1"), else ""."""
    try:
        i = int(hexid, 16) - FIRST
    except (TypeError, ValueError):
        return ""
    if not 0 <= i < COUNT:
        return ""
    first, rest = divmod(i, BUCKET1)
    out = "N" + str(first + 1)
    for bucket in (BUCKET2, BUCKET3):
        if rest < SUFFIX:
            return out + _suffix(rest)
        digit, rest = divmod(rest - SUFFIX, bucket)
        out += str(digit)
    if rest < SUFFIX:
        return out + _suffix(rest)
    digit, rest = divmod(rest - SUFFIX, BUCKET4)
    out += str(digit)
    return out + ((LETTERS + DIGITS)[rest - 1] if rest else "")


class _Table:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.loaded = False
        self.date = ""
        self.models: list[list[str]] = []
        self.index = b""

    def load(self, path: pathlib.Path = BUNDLED) -> None:
        with self.lock:
            if self.loaded:
                return
            self.loaded = True  # once, found or not
            try:
                raw = gzip.decompress(path.read_bytes())
                magic, head, index = raw.split(b"\n", 2)
                if magic != MAGIC or len(index) != 3 * COUNT:
                    return
                info = json.loads(head)
                self.date, self.models, self.index = str(info.get("date") or ""), list(info["models"]), index
            except (OSError, ValueError, KeyError, EOFError):
                pass


TABLE = _Table()


def lookup(hexid: str) -> tuple[str, str, str] | None:
    """(make, model, type) of a US-registered aircraft, or None (not registered, not in the US block, no table)."""
    try:
        i = int(hexid, 16) - FIRST
    except (TypeError, ValueError):
        return None
    if not 0 <= i < COUNT:
        return None
    if not TABLE.loaded:
        TABLE.load()
    if not TABLE.index:
        return None
    n = int.from_bytes(TABLE.index[3 * i:3 * i + 3], "big")
    if not n or n > len(TABLE.models):
        return None
    make, model, kind = TABLE.models[n - 1]
    return make, model, kind


def kind(type_code: str) -> str:
    """How the FAA's TYPE AIRCRAFT is drawn: "helicopter", "glider", "balloon", or "" (a plane)."""
    return KINDS.get(type_code or "", "")
