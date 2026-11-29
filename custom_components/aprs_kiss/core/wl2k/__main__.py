"""Try Winlink from the command line: one exchange with the CMS over telnet.

  python -m aprs_kiss_core.wl2k CALL [--to ADDR --subject S --body TEXT] [--dir DIR]

The Winlink password is read from WL2K_PASSWORD or asked for. Received messages go to DIR/CALL/in.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys

from . import INBOX, OUTBOX, SENT, Mailbox, Message, Session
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
    args = ap.parse_args()
    password = os.environ.get("WL2K_PASSWORD") or getpass.getpass("Winlink password (empty: none): ")
    box = Mailbox(args.dir, args.call)
    if args.to:
        box.add(OUTBOX, Message.new(args.call, [args.to], args.subject, args.body))

    def received(msg: Message) -> None:
        box.add(INBOX, msg)
        print(f"  received {msg.mid} from {msg.sender}: {msg.subject}")

    def sent(mid: str, rejected: bool) -> None:
        box.move(mid, OUTBOX, SENT)
        print(f"  sent {mid}" + (" (the server had it already)" if rejected else ""))

    session = Session(args.call, password, locator=args.locator)
    try:
        stats = asyncio.run(connect_cms(session, box.messages(OUTBOX), host=args.host, port=args.port,
                                        on_received=received, on_sent=sent, have=box.has))
    except Exception as err:  # noqa: BLE001 – a test tool: show what happened
        print("\n".join(session.log))
        print(f"error: {err}", file=sys.stderr)
        return 1
    print("\n".join(session.log))
    print(f"done: {len(stats.received)} received, {len(stats.sent)} sent; mailbox {box.dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
