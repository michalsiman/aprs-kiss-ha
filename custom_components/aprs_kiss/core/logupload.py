"""QSOs to online logbooks, one record a request, with the user's own login.

QRZ.com Logbook API: a form POST with the logbook's access key (the owner needs a QRZ subscription for it); the
answer is "RESULT=OK&LOGID=…", "RESULT=FAIL&REASON=…" or "RESULT=AUTH&…".
eQSL.cc real-time ADIF interface (https://www.eqsl.cc/qslcard/ImportADIF.txt): a multipart POST; the answer is a
page with "Result: 1 out of 1 records added", "Warning: … Bad record: Duplicate" or "Error: …".
Both need a BAND in the record.
"""

from __future__ import annotations

import re
import ssl
import urllib.parse
import urllib.request
import uuid

QRZ_URL = "https://logbook.qrz.com/api"
EQSL_URL = "https://www.eQSL.cc/qslcard/ImportADIF.cfm"
SERVICES = {"qrz": "QRZ", "eqsl": "eQSL"}
TIMEOUT = 20

_RESULT = re.compile(r"Result:\s*(\d+)\s+out of\s+(\d+)\s+records? added", re.IGNORECASE)
_ERROR = re.compile(r"Error:\s*([^<\r\n]+)", re.IGNORECASE)
_WARNING = re.compile(r"Warning:\s*([^<\r\n]+)", re.IGNORECASE)


class UploadError(Exception):
    """Nothing more can be uploaded now: no connection, a wrong login, the service down."""


class Rejected(UploadError):
    """The service did not take this one QSO; others may still go."""


def parse_qrz(body: str) -> str:
    """"added" or "duplicate" (it is there already); raises Rejected or UploadError."""
    got = {k.strip().upper(): v.strip() for k, v in urllib.parse.parse_qsl(body.strip())}
    result = (got.get("RESULT") or got.get("STATUS") or "").upper()
    reason = got.get("REASON", "")
    if result in ("OK", "REPLACE"):
        return "added"
    if result == "AUTH":
        raise UploadError(reason or "the access key was not accepted")
    if result == "FAIL":
        if "duplicate" in reason.lower():
            return "duplicate"
        raise Rejected(reason or "not accepted")
    raise UploadError("unexpected answer")


def parse_eqsl(body: str) -> str:
    """As parse_qrz, from eQSL's answer page."""
    if m := _ERROR.search(body):
        raise UploadError(m.group(1).strip())
    result = _RESULT.search(body)
    if result and int(result.group(1)) > 0:
        return "added"
    warnings = [w.strip() for w in _WARNING.findall(body)]
    if any("duplicate" in w.lower() for w in warnings):
        return "duplicate"
    if warnings or result:
        raise Rejected(warnings[0] if warnings else "not accepted")
    raise UploadError("unexpected answer")


def _tls() -> ssl.SSLContext:
    try:
        import certifi  # noqa: PLC0415

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _hide(text: str, secret: str) -> str:
    return text.replace(secret, "…") if secret else text


def _post(url: str, data: bytes, content_type: str, user_agent: str, secret: str) -> str:
    """The answer's text. The secret never goes into an error."""
    req = urllib.request.Request(url, data=data, headers={"User-Agent": user_agent, "Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=_tls()) as resp:  # noqa: S310 - fixed https URL
            return resp.read(200_000).decode("utf-8", "replace")
    except (OSError, ValueError) as err:
        raise UploadError(_hide(str(err), secret) or type(err).__name__) from None


def _answer(parse, body: str, secret: str) -> str:
    try:
        return parse(body)
    except UploadError as err:
        raise type(err)(_hide(str(err), secret)) from None


def send_qrz(record: str, key: str, user_agent: str) -> str:
    """One ADIF record into the QRZ logbook of this access key. Blocks."""
    data = urllib.parse.urlencode({"KEY": key, "ACTION": "INSERT", "ADIF": record}).encode("ascii")
    return _answer(parse_qrz, _post(QRZ_URL, data, "application/x-www-form-urlencoded", user_agent, key), key)


def multipart(fields: dict[str, str], filename: str, content: str, boundary: str) -> bytes:
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
             for name, value in fields.items()]
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="Filename"; filename="{filename}"\r\n'
                 f"Content-Type: text/plain\r\n\r\n{content}\r\n--{boundary}--\r\n")
    return "".join(parts).encode("utf-8")


def send_eqsl(record: str, user: str, password: str, user_agent: str) -> str:
    """One ADIF record to eQSL.cc. Blocks."""
    boundary = uuid.uuid4().hex
    data = multipart({"EQSL_USER": user, "EQSL_PSWD": password}, "aprsota.adi",
                     f"APRS OTA <ADIF_VER:5>3.1.4 <EOH>\n{record}", boundary)
    body = _post(EQSL_URL, data, f"multipart/form-data; boundary={boundary}", user_agent, password)
    return _answer(parse_eqsl, body, password)
