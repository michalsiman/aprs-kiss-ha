"""Which device or program a station sends with, from the APRS device identification database
(https://github.com/aprsorg/aprs-deviceid, by OH7LZB and volunteers, CC BY-SA 2.0).

  the destination ("tocall"):  OK1ABC>APDR16:…   → APRSdroid (APDR?? in the database)
  a Mic-E position (the destination carries the position), by its comment:
    new style   `…comment…_"      the comment starts with ` or ' and ends with the 2-character code
    Kenwood     >…comment…=       a prefix > or ], and maybe a suffix (= ^ & …)

A copy of the database comes with the app (tocalls.json); `refresh` fetches a fresh one once a week, as the
database asks, into the data folder, and `load` uses that one when it is there.
"""

from __future__ import annotations

import json
import logging
import random
import re
import ssl
import time
import urllib.request
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)

URL = "https://aprs-deviceid.aprsfoundation.org/tocalls.dense.json"
SOURCE = "https://github.com/aprsorg/aprs-deviceid"
BUNDLED = Path(__file__).with_name("tocalls.json")
CACHE_NAME = "tocalls.json"
REFRESH_EVERY = 7 * 24 * 3600
TIMEOUT = 15

_tocalls: list[tuple[re.Pattern[str], dict[str, Any]]] = []
_mice: dict[str, dict[str, Any]] = {}
_legacy: dict[str, dict[str, Any]] = {}
_loaded_from: Path | None = None
_seen: dict[str, dict[str, Any] | None] = {}  # tocall → found, so that each packet is not matched again


def _pattern(tocall: str) -> re.Pattern[str]:
    """The database's wildcards: ? any one character, n a digit, * anything after."""
    out = "".join("." if c == "?" else r"\d" if c == "n" else ".*" if c == "*" else re.escape(c) for c in tocall)
    return re.compile(out + r"\Z")


def _fixed(tocall: str) -> int:
    return sum(1 for c in tocall if c not in "?n*")


def use(data: dict[str, Any]) -> None:
    """Take the database (as tocalls.dense.json has it)."""
    global _tocalls, _mice, _legacy  # noqa: PLW0603
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    raw_tocalls = data.get("tocalls")
    if not isinstance(raw_tocalls, dict):
        raise ValueError("no tocalls")
    tocalls = {k: v for k, v in raw_tocalls.items() if isinstance(k, str) and isinstance(v, dict)}
    if not tocalls:
        raise ValueError("no tocalls")
    mice_raw = data.get("mice")
    legacy_raw = data.get("micelegacy")
    if (mice_raw is not None and not isinstance(mice_raw, dict)) or (
        legacy_raw is not None and not isinstance(legacy_raw, dict)
    ):
        raise ValueError("bad mice table")
    # the most specific first: APDR16 before APDR?? before APZ*
    order = sorted(tocalls, key=lambda k: (-_fixed(k), "*" in k, -len(k)))
    new_tocalls = [(_pattern(k), tocalls[k]) for k in order]
    new_mice = {k: v for k, v in (mice_raw or {}).items() if isinstance(k, str) and isinstance(v, dict)}
    new_legacy = {k: v for k, v in (legacy_raw or {}).items() if isinstance(k, str) and isinstance(v, dict)}
    _tocalls, _mice, _legacy = new_tocalls, new_mice, new_legacy
    _seen.clear()


def load(folder: Path | None = None) -> None:
    """The fetched copy in `folder` when there is a good one, else the one that came with the app."""
    global _loaded_from  # noqa: PLW0603
    for path in ([folder / CACHE_NAME] if folder else []) + [BUNDLED]:
        try:
            use(json.loads(path.read_text(encoding="utf-8")))
            _loaded_from = path
            return
        except (OSError, ValueError, TypeError, AttributeError) as err:
            if path == BUNDLED:
                _LOGGER.warning("No APRS device database: %s", err)


def _ensure() -> None:
    if not _tocalls:
        load()


def _mic_e(info: str) -> dict[str, Any] | None:
    comment = info[9:].rstrip("\r\n")
    if len(comment) >= 3 and comment[0] in "`'":
        found = _mice.get(comment[-2:])
        if found:
            return found
    if comment and comment[0] in ">]":  # Kenwood: the prefix and the last character, or the prefix alone
        if len(comment) > 1 and comment[0] + comment[-1] in _legacy:
            return _legacy[comment[0] + comment[-1]]
        return _legacy.get(comment[0])
    return None


def mic_e_comment(info: str, comment: str) -> str:
    """A Mic-E comment without the device's marks (APRS 1.2 ch. 10: "APRS display applications should remove
    any extra prefix and suffix before displaying the text"). The prefix is the 10th character of the information
    field: > or ] (Kenwood, maybe with a one-character suffix: TH-D74 ">…^"), or ` or ' (other makers, with a
    two-character suffix: Yaesu FT3D "`…_0"). `comment` is the text as parsed (the altitude, which follows the
    prefix, already taken out): ">testing^" from a TH-D74 → "testing"."""
    text = (comment or "").rstrip("\r\n")
    prefix = info[9:10]
    if not text or not prefix or prefix not in "`'>]" or text[0] != prefix:
        return text
    _ensure()
    if prefix in "`'":
        return text[1:-2] if len(text) >= 3 and text[-2:] in _mice else text[1:]
    return text[1:-1] if len(text) > 1 and prefix + text[-1] in _legacy else text[1:]


def identify(destination: str, info: str = "") -> dict[str, Any] | None:
    """{"vendor", "model", "class", …} of the device that sent a packet, or None when not known.
    `destination` is the AX.25 destination (an SSID is ignored), `info` the information field."""
    _ensure()
    if info[:1] in ("`", "'", "\x1c", "\x1d") and len(info) >= 10:
        return _mic_e(info)  # the destination is the latitude, not a device
    dest = (destination or "").split("-")[0].upper()
    if not dest.startswith("AP"):
        return None
    if dest not in _seen:
        if len(_seen) > 2000:
            _seen.clear()
        _seen[dest] = next((found for pattern, found in _tocalls if pattern.match(dest)), None)
    return _seen[dest]


# a callsign in the vendor: a developer ("Mike, NA7Q", "HA8LHT"), not a brand to show
_CALLSIGN = re.compile(r"\b[A-Z0-9]{1,3}\d[A-Z]{1,4}\b")
_NOBODY = {"", "unknown", "open source", "experimental", "generic"}


def text(found: dict[str, Any] | None) -> str:
    """'Kenwood TH-D75', 'APRSdroid' (without a vendor that is a person, 'Open Source' or 'unknown');
    '' for the database's 'Unknown' and 'Experimental' entries."""
    if not found:
        return ""
    model, vendor = str(found.get("model") or "").strip(), str(found.get("vendor") or "").strip()
    if model.lower() in _NOBODY:
        model = ""
    if vendor.lower() in _NOBODY or _CALLSIGN.search(vendor) or vendor.lower() in model.lower():
        vendor = ""
    if not model:
        return vendor
    return f"{vendor} {model}" if vendor else model


def from_raw(raw: str) -> str:
    """The device of a TNC2 line 'SRC>DEST,PATH:info', as text ('' when not known)."""
    head, _, info = (raw or "").partition(":")
    if not info or ">" not in head:
        return ""
    destination = head.split(">", 1)[1].split(",", 1)[0]
    return text(identify(destination, info))


def _tls() -> ssl.SSLContext:
    try:
        import certifi  # noqa: PLC0415

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def due(folder: Path, now: float | None = None) -> bool:
    try:
        age = (time.time() if now is None else now) - (folder / CACHE_NAME).stat().st_mtime
    except OSError:
        return True
    return age >= REFRESH_EVERY


def refresh(folder: Path, user_agent: str = "aprs-kiss") -> bool:
    """Fetch a fresh database into `folder` when the copy there is a week old (or missing), and use it.
    True when a new one was fetched. Blocking: run it in a thread."""
    if not due(folder):
        return False
    req = urllib.request.Request(URL, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=_tls()) as resp:  # noqa: S310 - fixed https URL
        body = resp.read()
    data = json.loads(body.decode("utf-8"))
    use(data)  # raises when it is not the database: nothing saved then
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / (CACHE_NAME + ".tmp")
    tmp.write_bytes(body)
    tmp.replace(folder / CACHE_NAME)
    return True


def refresh_delay() -> float:
    """Not everybody at the same second, as the database asks: some minutes after the start."""
    return random.uniform(120, 1800)  # noqa: S311 - not for security
