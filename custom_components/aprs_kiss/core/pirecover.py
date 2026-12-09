"""Raspberry Pi: a USB TNC lost (often after transmitting: RF into the USB cable) and how to get it back.

First the Pi's USB controllers are reset; if the TNC is still not there a minute later, the Pi restarts – at most
once in REBOOT_GAP, and only after the TNC has worked since the app started (a TNC simply left unplugged must not
restart the Pi again and again). Both need root: the Raspberry Pi installer lets the app's user run exactly these
two commands with sudo (/etc/sudoers.d/aprs-kiss)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .connection import find_serial

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

USB_RESET = "/opt/aprs-kiss/usb-reset"  # written by the installer: unbinds and binds the USB controllers
REBOOT = ("/usr/bin/systemctl", "reboot")
CHECK_EVERY = 10.0
RESET_AFTER = 30.0  # the TNC gone this long: reset the USB controllers
REBOOT_AFTER = 60.0  # and still gone this long after the reset: restart the Pi
REBOOT_GAP = 30 * 60  # never two restarts closer than this
STATE_FILE = "pi_recover.json"


def is_raspberry() -> bool:
    try:
        return "Raspberry Pi" in Path("/proc/device-tree/model").read_text(errors="replace")
    except OSError:
        return False


async def _as_root(*args: str) -> tuple[bool, str]:
    """sudo without a password prompt (-n): (worked, what went wrong)."""
    try:
        proc = await asyncio.create_subprocess_exec("sudo", "-n", *args, stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.PIPE)
        _out, err = await asyncio.wait_for(proc.communicate(), 30)
    except (OSError, asyncio.TimeoutError) as e:
        return False, str(e) or type(e).__name__
    return proc.returncode == 0, (err or b"").decode(errors="replace").strip()


async def reset_usb() -> tuple[bool, str]:
    return await _as_root(USB_RESET)


async def reboot() -> tuple[bool, str]:
    return await _as_root(*REBOOT)


class UsbRecovery:
    """Watches the TNC's USB port while the engine runs (Settings › TNC: "Recover the TNC after a USB dropout")."""

    def __init__(self, engine: Engine, folder: Path) -> None:
        self.engine, self.state_path = engine, folder / STATE_FILE
        self.worked = False  # the TNC has been connected since the app started
        self.gone_since: float | None = None
        self.reset_at: float | None = None

    def wanted(self) -> bool:
        conf = self.engine.config
        return bool(conf.tnc_usb_recover and conf.tnc_enabled and conf.connection == "serial" and is_raspberry())

    def _last_reboot(self) -> float:
        try:
            return float(json.loads(self.state_path.read_text()).get("reboot", 0))
        except (OSError, ValueError, AttributeError):
            return 0.0

    async def check(self, now: float | None = None) -> str | None:
        """One look; what was done ("reset", "reboot") or None."""
        now = time.time() if now is None else now
        if not self.wanted():
            self.gone_since = self.reset_at = None
            return None
        if self.engine.connection.connected:
            self.worked, self.gone_since, self.reset_at = True, None, None
            return None
        if not self.worked or os.path.exists(find_serial(self.engine.config.device)):
            return None  # never worked yet, or the port is there (the app is reconnecting to it)
        if self.gone_since is None:
            self.gone_since = now
            return None
        if self.reset_at is None:
            if now - self.gone_since < RESET_AFTER:
                return None
            self.reset_at = now
            ok, err = await reset_usb()
            _LOGGER.warning("TNC gone from USB: USB controllers reset%s", "" if ok else f" failed ({err})")
            return "reset"
        if now - self.reset_at < REBOOT_AFTER or now - self._last_reboot() < REBOOT_GAP:
            return None
        try:
            self.state_path.write_text(json.dumps({"reboot": now}))
        except OSError:
            _LOGGER.exception("Cannot note the restart; not restarting (it could repeat)")
            return None
        _LOGGER.warning("TNC still gone from USB after the reset: restarting the Raspberry Pi")
        ok, err = await reboot()
        if not ok:
            _LOGGER.warning("Restart failed: %s", err)
        return "reboot"

    async def run(self) -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY)
            try:
                await self.check()
            except Exception:  # noqa: BLE001 - the watch must go on
                _LOGGER.exception("USB recovery check")
