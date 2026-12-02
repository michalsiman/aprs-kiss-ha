"""Winlink over the internet: telnet to the CMS (the Winlink central servers).

The CMS asks "Callsign :" and "Password :"; the telnet password is the same for everyone ("CMSTelnet").
The account's own password is asked later, inside B2F (a ;PQ challenge – see session.py).
"""

from __future__ import annotations

import asyncio

from .message import Message
from .session import B2FError, Session, Stats

CMS_HOST = "server.winlink.org"
CMS_PORT = 8772
CMS_PASSWORD = "CMSTelnet"
CMS_CALL = "WL2K"


async def login(host: str, port: int, mycall: str, password: str = CMS_PASSWORD,
                timeout: float = 30.0) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    try:
        while True:
            raw = await asyncio.wait_for(reader.readuntil(b":"), timeout)
            line = raw.rsplit(b"\n", 1)[-1].rsplit(b"\r", 1)[-1].strip().lower().decode("latin-1")
            if line.startswith("callsign"):
                writer.write(mycall.upper().encode() + b"\r")
                await writer.drain()
            elif line.startswith("password"):
                writer.write(password.encode() + b"\r")
                await writer.drain()
                return reader, writer
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, OSError) as err:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass
        raise B2FError(f"telnet login to {host} failed: {err or type(err).__name__}") from err


async def connect_cms(session: Session, outbox: list[Message], *, host: str = CMS_HOST, port: int = CMS_PORT,
                      **callbacks) -> Stats:
    """Log in to the CMS over telnet and run one exchange."""
    reader, writer = await login(host, port, session.mycall)
    try:
        return await session.exchange(reader, writer, outbox, **callbacks)
    except asyncio.IncompleteReadError as err:
        raise B2FError("the server closed the connection") from err
    except asyncio.TimeoutError as err:
        raise B2FError("the server stopped answering") from err
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass
