"""What the app does right after it starts (computers and the Raspberry Pi): as it was left, or one job.

Chosen in Settings › App › After the start, or for one run with `--start <mode>` (also the environment variable
APRS_KISS_START), e.g. in a desktop shortcut or a systemd unit. The setting is kept; a mode given on the command line
counts only for that run: the values it switched are saved as they were before (unless changed meanwhile).

Modes:
    last      as the app was left (the default: tracker, digipeater, iGate and BBS remember being on)
    tracker   the tracker on, Transmit on
    digi      the APRS digipeater on (fill-in WIDE1-1 unless a mode is set), Transmit on
    igate     the iGate (APRS-IS, radio to the internet) on; Transmit only when the iGate also sends to the radio
    digigate  digipeater and iGate together, Transmit on
    bbs       BBS SERVER (only once its sentence was typed in the app), Transmit on
"""

from __future__ import annotations

import logging
import os
from typing import Any

from .config import Config

_LOGGER = logging.getLogger(__name__)

MODES = ("last", "tracker", "digi", "igate", "digigate", "bbs")
ENV = "APRS_KISS_START"


def from_args(argv: list[str]) -> str | None:
    """`--start MODE` or `--start=MODE` among the arguments (others are left alone), else APRS_KISS_START."""
    mode = None
    for i, arg in enumerate(argv):
        if arg == "--start" and i + 1 < len(argv):
            mode = argv[i + 1]
        elif arg.startswith("--start="):
            mode = arg.split("=", 1)[1]
    mode = (mode or os.environ.get(ENV, "")).strip().lower() or None
    if mode and mode not in MODES:
        _LOGGER.warning("Unknown start mode %r (one of: %s)", mode, ", ".join(MODES))
        return None
    return mode


def apply(config: Config, mode: str | None) -> tuple[Config, bool, dict[str, tuple[Any, Any]]]:
    """(the settings with the mode's job on, whether Transmit goes on, {key: (before, now)} for what changed)."""
    if not mode or mode == "last" or not config.configured:
        return config, False, {}
    data = config.to_dict()
    want: dict[str, Any] = {"tak_enabled": False}
    tx = True
    if mode == "tracker":
        want["tracker_on"] = True
        want["bbs_enabled"] = False
    if mode in ("digi", "digigate"):
        want["digi_mode"] = config.digi_mode if config.digi_mode != "off" else "fillin"
        want["bbs_enabled"] = False
    if mode in ("igate", "digigate"):
        if not config.licence_confirmed:
            _LOGGER.warning("Start mode %s: APRS-IS needs the licence sentence confirmed in Settings first", mode)
        else:
            want.update(aprsis_enabled=True, igate_rx=True)
        want["bbs_enabled"] = False
        if mode == "igate":
            tx = bool(config.igate_tx)
    if mode == "bbs":
        if not config.bbs_sentence_ok:
            _LOGGER.warning("Start mode bbs: switch BBS SERVER on once in the app first (its sentence)")
            return config, False, {}
        want["bbs_enabled"] = True
    changed = {k: (data[k], v) for k, v in want.items() if data.get(k) != v}
    data.update(want)
    _LOGGER.info("Start mode %s: %s", mode, ", ".join(f"{k}={v}" for k, (_o, v) in changed.items()) or "already so")
    return Config.from_dict(data).validate(), tx, changed
