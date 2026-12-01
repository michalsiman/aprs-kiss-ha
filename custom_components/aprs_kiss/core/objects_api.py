"""A small REST API for our APRS objects, so that another program – on this computer, a Raspberry Pi or a server –
can make, change, switch and delete them (a club's repeater list, a contest logger, a script on a timer).

JSON over HTTP, described by OpenAPI 3 (GET /api/v1/openapi.json). Every request carries the key from Settings:

  Authorization: Bearer <key>

  GET    /api/v1/status               the app's version and callsign
  GET    /api/v1/objects              all of ours
  GET    /api/v1/objects/{name}       one
  PUT    /api/v1/objects/{name}       make it, or replace all it says (lat and lon needed)
  PATCH  /api/v1/objects/{name}       change some of it ("enabled": false switches it off, "name" renames it)
  DELETE /api/v1/objects/{name}       off the maps (sent as killed) and out of the list

Only the standard library: a few requests a minute need no web framework.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hmac
import json
import logging
import math
import secrets
import time
import urllib.parse
from typing import TYPE_CHECKING, Any

from . import objects as obj

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

DEFAULT_PORT = 8765
PREFIX = "/api/v1"
MAX_BODY = 64 * 1024
TIMEOUT = 15.0

FIELDS = {"lat", "lon", "symbol", "comment", "frequency_mhz", "tone_hz", "offset_khz", "via", "every_minutes",
          "start", "until", "enabled", "name"}


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def new_key() -> str:
    return secrets.token_urlsafe(24)


# ─── objects as JSON ─────────────────────────────────────────────────────────

def _iso(ts: float | None) -> str | None:
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts else None


def parse_time(value: Any, end: bool = False) -> float | None:
    """'2027-05-10' (a whole day: its start, or with `end` the start of the next one), '2027-05-10T18:00'
    (local time), '2027-05-10T18:00:00+02:00' or '…Z'; a number is epoch seconds; null → None."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            raise ApiError(400, "start/until: a finite number")
        return float(value)
    if not isinstance(value, str):
        raise ApiError(400, "start/until: an ISO 8601 date or time, or null")
    text = value.strip()
    if len(text) == 10:
        try:
            return obj.parse_day(text, end=end)
        except ValueError:
            raise ApiError(400, f"Not a date: {value}") from None
    try:
        moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return moment.timestamp()  # naive: local time
    except (ValueError, OverflowError, OSError):
        raise ApiError(400, f"Not an ISO 8601 time: {value}") from None


def state_of(entry: dict[str, Any], now: float | None = None) -> str:
    now = time.time() if now is None else now
    if entry.get("off"):
        return "ended" if entry.get("ended") else "off"
    if entry.get("start") and entry["start"] > now:
        return "waiting"
    return "on"


def to_json(entry: dict[str, Any]) -> dict[str, Any]:
    return {"name": entry["name"], "lat": entry["lat"], "lon": entry["lon"], "symbol": entry["symbol"],
            "comment": entry.get("comment") or "", "frequency_mhz": entry.get("mhz"), "tone_hz": entry.get("tone"),
            "offset_khz": entry.get("offset_khz"), "via": entry.get("via", "both"),
            "every_minutes": entry.get("minutes", obj.DEFAULT_MINUTES), "start": _iso(entry.get("start")),
            "until": _iso(entry.get("until")), "enabled": not entry.get("off"), "state": state_of(entry),
            "sent": entry.get("sent", 0), "last_sent": _iso(entry.get("last_sent")),
            "packet": obj.entry_info(entry)}


def _number(body: dict, key: str, default: Any = None) -> Any:
    value = body.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApiError(400, f"{key}: a number")
    if not math.isfinite(value):
        raise ApiError(400, f"{key}: a finite number")
    return value


def from_json(body: dict[str, Any], old: dict[str, Any] | None = None) -> dict[str, Any]:
    """The send_object arguments from a PUT body (old = None) or a PATCH body over an object we have."""
    if not isinstance(body, dict):
        raise ApiError(400, "The body is a JSON object")
    unknown = set(body) - FIELDS
    if unknown:
        raise ApiError(400, f"Unknown fields: {', '.join(sorted(unknown))}")
    base = {} if old is None else {
        "lat": old["lat"], "lon": old["lon"], "symbol": old["symbol"], "comment": old.get("comment") or "",
        "frequency_mhz": old.get("mhz"), "tone_hz": old.get("tone"), "offset_khz": old.get("offset_khz"),
        "via": old.get("via", "both"), "every_minutes": old.get("minutes", obj.DEFAULT_MINUTES),
        "start": old.get("start"), "until": old.get("until"), "enabled": not old.get("off")}
    merged = {**base, **body}
    if merged.get("lat") is None or merged.get("lon") is None:
        raise ApiError(400, "lat and lon are needed")
    via = merged.get("via", "both")
    if via not in ("radio", "internet", "both"):
        raise ApiError(400, "via: radio, internet or both")
    enabled = merged.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ApiError(400, "enabled: true or false")
    for key in ("symbol", "comment"):
        if key in merged and merged[key] is not None and not isinstance(merged[key], str):
            raise ApiError(400, f"{key}: a text")
    minutes = _number(merged, "every_minutes", obj.DEFAULT_MINUTES)
    return {"lat": float(_number(merged, "lat")), "lon": float(_number(merged, "lon")),
            "symbol": merged.get("symbol") or "/r", "comment": merged.get("comment") or "",
            "mhz": _number(merged, "frequency_mhz"), "tone": _number(merged, "tone_hz"),
            "offset_khz": _number(merged, "offset_khz"), "via": via,
            "minutes": int(minutes if minutes is not None else obj.DEFAULT_MINUTES),
            "start": parse_time(body["start"]) if "start" in body else merged.get("start"),
            "until": parse_time(body["until"], end=True) if "until" in body else merged.get("until"),
            "enabled": enabled}


# ─── the server ─────────────────────────────────────────────────────────────

class ObjectsApi:
    """The HTTP server, run by the engine while Settings › API has it on."""

    def __init__(self, engine: Engine, key: str, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> None:
        self.engine, self.key, self.host, self.port = engine, key, host, port
        self.server: asyncio.base_events.Server | None = None
        self.error = ""
        self.requests = 0

    async def start(self) -> None:
        try:
            self.server = await asyncio.start_server(self._client, self.host, self.port)
            self.port = self.server.sockets[0].getsockname()[1]
            self.error = ""
            _LOGGER.info("Objects API on http://%s:%d%s", self.host, self.port, PREFIX)
        except OSError as err:
            self.error = str(err)
            _LOGGER.warning("Objects API not started: %s", err)

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            status, body = await asyncio.wait_for(self._request(reader), TIMEOUT)
        except ApiError as err:
            status, body = err.status, {"error": str(err)}
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, UnicodeDecodeError):
            writer.close()
            return
        except Exception as err:  # noqa: BLE001 - a bug must not end the server: the caller sees it
            _LOGGER.exception("Objects API")
            status, body = 500, {"error": str(err)}
        data = b"" if body is None else json.dumps(body, ensure_ascii=False, indent=1).encode()
        reason = {200: "OK", 201: "Created", 204: "No Content", 400: "Bad Request", 401: "Unauthorized",
                  404: "Not Found", 405: "Method Not Allowed", 413: "Payload Too Large", 500: "Internal Server Error",
                  503: "Service Unavailable"}.get(status, "")
        head = [f"HTTP/1.1 {status} {reason}", "Connection: close", f"Content-Length: {len(data)}"]
        if data:
            head.append("Content-Type: application/json; charset=utf-8")
        if status == 401:
            head.append('WWW-Authenticate: Bearer realm="APRS & Packet"')
        try:
            writer.write(("\r\n".join(head) + "\r\n\r\n").encode() + data)
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    async def _request(self, reader: asyncio.StreamReader) -> tuple[int, Any]:
        line = (await reader.readline()).decode("latin-1").strip()
        try:
            method, target, _version = line.split(" ", 2)
        except ValueError:
            raise ApiError(400, "Not an HTTP request") from None
        headers: dict[str, str] = {}
        while True:
            h = (await reader.readline()).decode("latin-1")
            if h in ("\r\n", "\n", ""):
                break
            k, _, v = h.partition(":")
            headers[k.strip().lower()] = v.strip()
        try:
            length = int(headers.get("content-length") or 0)
        except ValueError:
            raise ApiError(400, "Invalid Content-Length") from None
        if length < 0:
            raise ApiError(400, "Invalid Content-Length")
        if length > MAX_BODY:
            raise ApiError(413, "The body is too big")
        raw = await reader.readexactly(length) if length else b""
        self.requests += 1
        path = urllib.parse.urlsplit(target).path.rstrip("/")
        if path == PREFIX + "/openapi.json" and method == "GET":
            return 200, openapi()
        auth = headers.get("authorization", "")
        given = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not self.key or not hmac.compare_digest(given.encode(), self.key.encode()):
            await asyncio.sleep(1.0)  # guessing the key: slowly
            raise ApiError(401, "A valid key is needed: Authorization: Bearer <key> (Settings › API)")
        body = None
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
            except ValueError:
                raise ApiError(400, "The body is not JSON") from None
        return await self.handle(method, path, body)

    async def handle(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        """One call (the HTTP part done): (status, JSON body or None)."""
        from .engine import TransmitRefused  # noqa: PLC0415

        engine = self.engine
        if path == PREFIX + "/status":
            if method != "GET":
                raise ApiError(405, "GET only")
            from .config import VERSION  # noqa: PLC0415

            return 200, {"app": "APRS & Packet", "version": VERSION,
                         "callsign": str(engine.me) if engine.config.configured else None,
                         "transmit": engine.tx_enabled, "objects": len(engine.objects.live())}
        if path == PREFIX + "/objects":
            if method != "GET":
                raise ApiError(405, "GET only (PUT /objects/{name} makes one)")
            return 200, [to_json(e) for e in sorted(engine.objects.live(), key=lambda e: e["name"])]
        if not path.startswith(PREFIX + "/objects/"):
            raise ApiError(404, "No such path: see /api/v1/openapi.json")
        name = urllib.parse.unquote(path[len(PREFIX + "/objects/"):]).strip()
        old = engine.objects.get(name)
        try:
            if method == "GET":
                if not old:
                    raise ApiError(404, f"No object {name}")
                return 200, to_json(old)
            if method == "DELETE":
                if not old:
                    raise ApiError(404, f"No object {name}")
                await engine.delete_object(name)
                return 204, None
            if method in ("PUT", "PATCH"):
                if method == "PATCH" and not old:
                    raise ApiError(404, f"No object {name} (PUT makes one)")
                args = from_json(body if body is not None else {}, old if method == "PATCH" else None)
                new_name = (body or {}).get("name", name) if method == "PATCH" else name
                if not isinstance(new_name, str):
                    raise ApiError(400, "name: a text")
                try:
                    new_name = obj.clean_name(new_name)
                except ValueError as err:
                    raise ApiError(400, str(err)) from None
                if new_name != name and engine.objects.get(new_name):
                    raise ApiError(400, f"There is an object {new_name} already")
                entry = await engine.send_object(
                    new_name, args["lat"], args["lon"], args["symbol"], args["comment"], mhz=args["mhz"],
                    tone=args["tone"], offset_khz=args["offset_khz"], via=args["via"], minutes=args["minutes"],
                    replaces=name if new_name != name and old else None, start=args["start"], until=args["until"],
                    enabled=args["enabled"])
                return (200 if old else 201), to_json(entry)
            raise ApiError(405, "GET, PUT, PATCH or DELETE")
        except ValueError as err:
            raise ApiError(400, str(err)) from None
        except (TransmitRefused, ConnectionError) as err:
            raise ApiError(503, f"Not sent, nothing changed: {err}") from None


# ─── OpenAPI ────────────────────────────────────────────────────────────────

def openapi() -> dict[str, Any]:
    from .config import VERSION  # noqa: PLC0415

    obj_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "maxLength": obj.NAME_MAX, "readOnly": True,
                     "description": "1–9 printable ASCII characters (accents dropped)"},
            "lat": {"type": "number", "minimum": -90, "maximum": 90},
            "lon": {"type": "number", "minimum": -180, "maximum": 180},
            "symbol": {"type": "string", "minLength": 2, "maxLength": 2, "default": "/r",
                       "description": "APRS symbol: table and code, e.g. /r repeater, /E event, /; camp"},
            "comment": {"type": "string", "maxLength": obj.COMMENT_MAX},
            "frequency_mhz": {"type": ["number", "null"], "description": "sent as 145.600MHz before the comment"},
            "tone_hz": {"type": ["number", "null"], "description": "CTCSS, sent as T088"},
            "offset_khz": {"type": ["number", "null"], "description": "repeater shift, e.g. -600"},
            "via": {"type": "string", "enum": ["radio", "internet", "both"], "default": "both"},
            "every_minutes": {"type": "integer", "enum": list(obj.MINUTES), "default": obj.DEFAULT_MINUTES,
                              "description": f"under {obj.MIN_RADIO_MINUTES} only with via=internet"},
            "start": {"type": ["string", "null"], "description": "ISO 8601: a date (from its start) or a time"},
            "until": {"type": ["string", "null"], "description": "ISO 8601: a date (to its end) or a time"},
            "enabled": {"type": "boolean", "default": True},
            "state": {"type": "string", "enum": ["on", "waiting", "off", "ended"], "readOnly": True},
            "sent": {"type": "integer", "readOnly": True},
            "last_sent": {"type": ["string", "null"], "readOnly": True},
            "packet": {"type": "string", "readOnly": True, "description": "the information field as sent"},
        },
    }
    name = {"name": "name", "in": "path", "required": True, "schema": {"type": "string"}}
    one = {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Object"}}}}
    error = {"description": "error", "content": {"application/json": {"schema": {
        "type": "object", "properties": {"error": {"type": "string"}}}}}}
    return {
        "openapi": "3.1.0",
        "info": {"title": "APRS & Packet – APRS objects", "version": VERSION,
                 "description": "Make, change, switch and delete the APRS objects the app sends."},
        "servers": [{"url": PREFIX}],
        "components": {"securitySchemes": {"key": {"type": "http", "scheme": "bearer"}},
                       "schemas": {"Object": obj_schema}},
        "security": [{"key": []}],
        "paths": {
            "/status": {"get": {"summary": "Version, callsign, transmitting", "responses": {"200": {"description": "ok"}}}},
            "/objects": {"get": {"summary": "All our objects", "responses": {"200": {
                "description": "a list", "content": {"application/json": {"schema": {
                    "type": "array", "items": {"$ref": "#/components/schemas/Object"}}}}}}}},
            "/objects/{name}": {
                "parameters": [name],
                "get": {"summary": "One object", "responses": {"200": {"description": "ok", **one}, "404": error}},
                "put": {"summary": "Make it or replace it (lat, lon needed); sent at once unless it starts later",
                        "requestBody": one,
                        "responses": {"200": {"description": "replaced", **one}, "201": {"description": "made", **one},
                                      "400": error, "503": error}},
                "patch": {"summary": "Change some of it; {\"enabled\": false} switches it off, \"name\" renames it",
                          "requestBody": one, "responses": {"200": {"description": "ok", **one}, "400": error,
                                                            "404": error, "503": error}},
                "delete": {"summary": "Off the maps (sent as killed) and out of the list",
                           "responses": {"204": {"description": "deleted"}, "404": error}},
            },
        },
    }
