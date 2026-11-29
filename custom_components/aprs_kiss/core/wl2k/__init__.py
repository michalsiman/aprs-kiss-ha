"""Winlink e-mail over B2F: the protocol, the message format, the mailbox and the transports.

Self-contained (only the standard library), so it can move to its own package or app later.
"""

from .mailbox import ARCHIVE, FOLDERS, INBOX, OUTBOX, SENT, Mailbox
from .message import Attachment, Message, address, display_address
from .session import B2FError, LoginFailed, Session, Stats, secure_login_response

__all__ = ["ARCHIVE", "FOLDERS", "INBOX", "OUTBOX", "SENT", "Attachment", "B2FError", "LoginFailed", "Mailbox",
           "Message", "Session", "Stats", "address", "display_address", "secure_login_response"]
