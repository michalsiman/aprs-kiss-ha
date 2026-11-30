"""Try Winlink from the command line: one exchange with the CMS over telnet.

  python -m aprs_kiss_core.wl2k CALL [--to ADDR --subject S --body TEXT --attach FILE] [--dir DIR]
                                     [--host cms-z.winlink.org] [--log FILE]

--log appends the whole exchange (both sides, with the time) to FILE: what the Winlink Development Team asks
to see before registering a client.

The Winlink password is read from WL2K_PASSWORD or asked for. Received messages go to DIR/CALL/in.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys

import datetime as dt
from pathlib import Path

from . import INBOX, OUTBOX, SENT, Attachment, Mailbox, Message, Session
from .telnet import CMS_HOST, CMS_PORT, connect_cms


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m aprs_kiss_core.wl2k")
    ap.add_argument("call")
    ap.add_argument("--to")
    ap.add_argument("--subject", default="Test")
    ap.add_argument("--body", default="Test from APRS & Packet.")
    ap.add_argument("--dir", default=os.path.expanduser("~/.local/share/aprs-kiss/winlink"))
    ap.add_argument("--host", default=CMS_HOST)
    ap.add_argument("--port", type=int, default=CMS_PORT)
    ap.add_argument("--locator", default="")
    ap.add_argument("--attach", action="append", default=[], help="a file to attach (more than once: more files)")
    ap.add_argument("--log", help="append the exchange to this file")
    args = ap.parse_args()
    password = os.environ.get("WL2K_PASSWORD") or getpass.getpass("Winlink password (empty: none): ")
    box = Mailbox(args.dir, args.call)
    if args.to:
        files = [Attachment(Path(f).name, Path(f).read_bytes()) for f in args.attach]
        box.add(OUTBOX, Message.new(args.call, [args.to], args.subject, args.body, files=files))

    def received(msg: Message) -> None:
        box.add(INBOX, msg)
        print(f"  received {msg.mid} from {msg.sender}: {msg.subject}")

    def sent(mid: str, rejected: bool) -> None:
        box.move(mid, OUTBOX, SENT)
        print(f"  sent {mid}" + (" (the server had it already)" if rejected else ""))

    from ..config import VERSION  # noqa: PLC0415 – the app's version in our SID, as the app sends it

    session = Session(args.call, password, locator=args.locator, version=VERSION)
    started = dt.datetime.now(dt.timezone.utc)

    def keep_log(result: str) -> None:
        if args.log:
            with open(args.log, "a", encoding="utf-8") as f:
                f.write(f"=== {started:%Y-%m-%d %H:%M:%S} UTC  {args.host}:{args.port}  {args.call}\n")
                f.write("\n".join(session.log) + f"\n--- {result}\n\n")

    try:
        stats = asyncio.run(connect_cms(session, box.messages(OUTBOX), host=args.host, port=args.port,
                                        on_received=received, on_sent=sent, have=box.has))
    except Exception as err:  # noqa: BLE001 – a test tool: show what happened
        print("\n".join(session.log))
        print(f"error: {err}", file=sys.stderr)
        keep_log(f"error: {err}")
        return 1
    print("\n".join(session.log))
    keep_log(f"done: {len(stats.received)} received, {len(stats.sent)} sent")
    print(f"done: {len(stats.received)} received, {len(stats.sent)} sent; mailbox {box.dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
