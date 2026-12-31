"""ADS-B aircraft for the map: from the user's own receiver or from the internet. Shown only, never sent.

Nothing here touches APRS: the aircraft are kept apart from the stations heard, are never transmitted, never
gated to APRS-IS and never put in the station list. The map draws them in a layer of their own.

Sources (Settings › ADS-B aircraft):
  * the user's own receiver: readsb, dump1090-fa, tar1090, PiAware, the feeder images – the aircraft.json they
    serve over HTTP (http://<host>/tar1090/data/aircraft.json, /skyaware/data/…, /data/…);
  * adsb.fi's open data (https://github.com/adsbfi/opendata): no key and no account; personal, non-commercial use, at
    most one request a second, and adsb.fi named with a link to its home page wherever its data are shown.
  * airplanes.live (https://airplanes.live/api-docs/): with the user's own API key (sent in the X-API-Key
    header, never in an address, an error or a log); its terms allow personal, non-commercial use. Aircraft
    within a radius (at most 250 NM) of a point. We ask every few seconds, and only while the map is on screen.
  * ADS-B Exchange's Community API (https://rapidapi.com/adsbx/api/adsbexchange-com1), through RapidAPI with
    the user's own key (x-rapidapi-key): about $10 a month for 10,000 requests, personal non-commercial use.
  (The OpenSky Network is left out on purpose: its terms want a written licence for its REST API in any live
  product.)
All of them answer in the same JSON (readsb's): hex, flight, r, t, lat, lon,
alt_baro, gs, track, squawk, emergency, …
"""

from __future__ import annotations

import base64
import colorsys
import http.client
import json
import math
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import faa
from .units import KM_PER_MI

SOURCES = ("off", "local", "adsb_fi", "airplanes_live", "adsbexchange")
ONLINE = ("adsb_fi", "airplanes_live", "adsbexchange")
SITES = {"adsb_fi": "adsb.fi", "airplanes_live": "airplanes.live", "adsbexchange": "ADS-B Exchange"}
HOMES = {"adsb_fi": "https://adsb.fi/", "airplanes_live": "https://airplanes.live/",
         "adsbexchange": "https://www.adsbexchange.com/"}  # linked where the data are credited (adsb.fi asks for it)
ADSB_FI = "https://opendata.adsb.fi/api/v3/lat/{lat:.4f}/lon/{lon:.4f}/dist/{nm}"
ADSB_FI_TERMS = "https://github.com/adsbfi/opendata#terms"  # personal, non-commercial use; one request a second
AIRPLANES_LIVE = "https://api.airplanes.live/v2/point/{lat:.4f}/{lon:.4f}/{nm}"
AIRPLANES_LIVE_DOCS = "https://airplanes.live/api-docs/"  # the API and its key (X-API-Key)
AIRPLANES_LIVE_TERMS = "https://airplanes.live/terms-of-use/"  # personal, non-commercial use
TRACK_URL = "https://globe.airplanes.live/?icao={hex}"  # where a tapped aircraft is shown in full
TRACK_URLS = {"adsb_fi": "https://globe.adsb.fi/?icao={hex}", "adsbexchange": "https://globe.adsbexchange.com/?icao={hex}"}
ADSBX_HOST = "adsbexchange-com1.p.rapidapi.com"
ADSBX = "https://" + ADSBX_HOST + "/v2/lat/{lat:.4f}/lon/{lon:.4f}/dist/{nm}/"
ADSBX_DOCS = "https://rapidapi.com/adsbx/api/adsbexchange-com1"
ADSBX_TERMS = ADSBX_DOCS  # its terms are on the RapidAPI listing: personal, non-commercial use
MAX_NM = 250  # the largest radius the online services take
RADIUS_CHOICES_KM = (5, 10, 25, 50, 100, 200, 400)
RADIUS_CHOICES_MI = (5, 10, 15, 30, 60, 125, 250)  # with miles: round ones of their own, kept as km
MIN_RADIUS_KM = 5
# where the usual receiver programs serve the file, tried in this order when only a host is given
LOCAL_PATHS = ("/tar1090/data/aircraft.json", "/skyaware/data/aircraft.json", "/dump1090-fa/data/aircraft.json",
               "/dump1090/data/aircraft.json", "/data/aircraft.json",
               "/data.json")  # the original dump1090 (antirez's; EmComm Tools runs it on port 1090)
LOCAL_SECONDS = 2.0  # how often the own receiver is asked (it writes the file every second)
ONLINE_SECONDS = 5.0  # adsb.fi, airplanes.live: well under their one request a second
ADSBX_SECONDS = 10.0  # ADS-B Exchange: 10,000 requests a month are about 28 hours of map at this pace
MAX_HOLD_SECONDS = 3600  # told to wait (429): at most this long before trying again
IDLE_SECONDS = 20.0  # nobody looked at the map for this long: asking stops
TIMEOUT = 6
MAX_BYTES = 8_000_000  # a busy receiver's file is a few hundred kB
FADE_SECONDS = 30  # no position for this long: drawn faded
DROP_SECONDS = 120  # …and for this long: gone
TRAIL_SECONDS = 300  # the trail behind each aircraft
TRAIL_POINTS = 60
# squawks that mean trouble: drawn red, never faded
EMERGENCY_SQUAWKS = {"7500": "hijack", "7600": "radio", "7700": "emergency"}
AIRCRAFT_SYMBOLS = {"/'", "/^", "\\^", "/O", "/X", "\\'", "\\O", "\\X"}  # planes, balloons, helicopters
MATCH_KM = 20.0  # an APRS station named like an aircraft, this near it: the same one
MATCH_MINUTES = 30  # …heard this recently
_OGN = re.compile(r"^(?:FLR|ICA|OGN)([0-9A-F]{6})$")
_ID = re.compile(r"[^A-Z0-9]")


class AdsbError(Exception):
    """The receiver or the service could not be asked, or its answer was not aircraft. `retry_after`: seconds the
    service asked us to wait (too many requests, credits used up)."""

    def __init__(self, text: str, retry_after: float = 0.0) -> None:
        super().__init__(text)
        self.retry_after = retry_after


def interval(source: str) -> float:
    """Seconds between two questions to this source."""
    if source == "local":
        return LOCAL_SECONDS
    if source == "adsbexchange":
        return ADSBX_SECONDS
    return ONLINE_SECONDS


def track_url(source: str, hexid: str) -> str:
    return TRACK_URLS.get(source, TRACK_URL).format(hex=hexid)


def _tls() -> ssl.SSLContext:
    try:
        import certifi  # noqa: PLC0415 - the phones have no system certificates for Python

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _retry_after(err: urllib.error.HTTPError) -> float:
    for name in ("X-Rate-Limit-Retry-After-Seconds", "Retry-After"):
        value = _num((err.headers or {}).get(name))
        if value is not None and value > 0:
            return min(float(MAX_HOLD_SECONDS), value)
    return 60.0


class _Redirect(urllib.request.HTTPRedirectHandler):
    """A redirect to another host, port or scheme goes without the keys and passwords: only to the address the
    user gave them for."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201 - urllib's own
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            was, now = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(new.full_url)
            if (was.scheme.lower(), (was.netloc or "").lower()) != (now.scheme.lower(), (now.netloc or "").lower()):
                for name in list(new.headers):
                    if name.lower() not in ("user-agent", "accept"):
                        del new.headers[name]
        return new


def _get(url: str, user_agent: str, key: str = "", headers: dict[str, str] | None = None,
         refused: str = "API key refused") -> Any:
    """GET JSON. `key`: airplanes.live's X-API-Key; `headers`: others (a key or password in them is a secret too);
    `refused`: what a 401/403 then says. An error never carries a secret: they go in headers only, never in the
    address, and not along a redirect to another host."""
    sent = {"User-Agent": user_agent, "Accept": "application/json", **(headers or {})}
    if key:
        sent["X-API-Key"] = key
    secret = bool(key or headers)
    req = urllib.request.Request(url, headers=sent)
    try:
        ctx = _tls() if url.lower().startswith("https:") else None
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), _Redirect())
        with opener.open(req, timeout=TIMEOUT) as resp:  # http(s) only, checked
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as err:
        if err.code == 429:
            wait = _retry_after(err)
            raise AdsbError(f"too many requests or credits used up: again in {round(wait / 60) or 1} min",
                            retry_after=wait) from None
        if secret and err.code in (401, 403):
            raise AdsbError(refused) from None
        raise AdsbError(f"{err.code} {err.reason}") from None
    except OSError as err:
        raise AdsbError(str(getattr(err, "reason", None) or err) or type(err).__name__) from None
    except http.client.HTTPException as err:  # an address or an answer that is not HTTP; its text may quote the address
        raise AdsbError(type(err).__name__) from None
    if len(data) > MAX_BYTES:
        raise AdsbError("answer too large")
    try:
        return json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        raise AdsbError("not JSON") from None


LOGIN_REFUSED = "username or password refused"
LOGIN_NEEDED = "the receiver asks for a username and password (http://user:password@host/…)"
BAD_ADDRESS = "the receiver's address can't be read (in a password write / as %2F, # as %23, ? as %3F, % as %25)"


def _split(address: str) -> urllib.parse.SplitResult | None:
    """The receiver's address taken apart ("host" alone: http), None when it is not an http(s) one."""
    text = (address or "").strip()
    try:
        parts = urllib.parse.urlsplit(text if "://" in text else "http://" + text)
        _ = parts.port  # a port that is no number (a password with a bare / or # in it): ValueError
    except ValueError:
        return None
    return parts if parts.scheme in ("http", "https") and parts.hostname else None


def local_urls(text: str) -> list[str]:
    """Where to ask the user's receiver: the address as typed when it names a .json file, else the usual paths
    on that host (and port). "192.0.2.5", "piaware.local:8080", "http://host/tar1090" all work. Without the
    user:password@ (login() has those): these addresses are shown and logged."""
    parts = _split(text)
    if parts is None:
        return []
    base = f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"
    path = parts.path.rstrip("/")
    if path.endswith(".json"):
        return [base + path]
    if path.endswith("/data"):
        return [f"{base}{path}/aircraft.json"]
    if path:  # http://host/tar1090: its data folder first
        return [f"{base}{path}/data/aircraft.json", *(base + p for p in LOCAL_PATHS)]
    return [base + p for p in LOCAL_PATHS]


def login(address: str) -> dict[str, str]:
    """The header for the user:password@ in the receiver's address (HTTP basic authentication: a web server's
    proxy in front of it), or none."""
    parts = _split(address)
    if parts is None or not (parts.username or parts.password):
        return {}
    pair = f"{urllib.parse.unquote(parts.username or '')}:{urllib.parse.unquote(parts.password or '')}"
    return {"Authorization": "Basic " + base64.b64encode(pair.encode()).decode("ascii")}


def fetch_local(address: str, user_agent: str, known: str = "") -> tuple[Any, str]:
    """(the receiver's answer, the address that answered, without a password). `known`: the one that answered
    last time, tried first."""
    urls, headers = local_urls(address), login(address)
    if not urls:
        raise AdsbError(BAD_ADDRESS if (address or "").strip() else "no receiver address")
    if known in urls:
        urls.remove(known)
        urls.insert(0, known)
    last: AdsbError | None = None
    for url in urls:
        try:
            payload = _get(url, user_agent, headers=headers, refused=LOGIN_REFUSED)
        except AdsbError as err:
            if str(err) == LOGIN_REFUSED:  # the host is there and said no: no guessing at other paths
                raise
            if str(err).startswith("401 "):
                raise AdsbError(LOGIN_NEEDED) from None
            last = err
            continue
        if (isinstance(payload, dict) and isinstance(payload.get("aircraft"), list)) or isinstance(payload, list):
            return payload, url
        last = AdsbError("no aircraft list")
    raise last or AdsbError("no answer")


def online_radius_nm(km: float) -> int:
    """The radius to ask a service for, in its whole nautical miles: rounded up, so none is missing at the edge of the
    circle (keep_within drops those just outside it)."""
    return max(1, min(MAX_NM, math.ceil(km / 1.852)))


def radius_choices(miles: bool) -> tuple[float, ...]:
    """The distances offered in Settings, in km: round ones in the user's own unit."""
    return tuple(round(mi * KM_PER_MI, 2) for mi in RADIUS_CHOICES_MI) if miles else RADIUS_CHOICES_KM


def radius_nearest(km: float, miles: bool) -> float:
    """A saved distance as the nearest of the choices (100 km from an older version, now with miles: 60 mi)."""
    return min(radius_choices(miles), key=lambda choice: abs(choice - km))


def fetch_adsbfi(lat: float, lon: float, radius_km: float, user_agent: str) -> Any:
    """Aircraft within the radius of the point, from adsb.fi's open data: no key."""
    return _get(ADSB_FI.format(lat=lat, lon=lon, nm=online_radius_nm(radius_km)), user_agent)


def fetch_online(lat: float, lon: float, radius_km: float, user_agent: str, key: str) -> Any:
    """Aircraft within the radius of the point, from airplanes.live, with the user's API key."""
    if not key:
        raise AdsbError("no API key")
    return _get(AIRPLANES_LIVE.format(lat=lat, lon=lon, nm=online_radius_nm(radius_km)), user_agent, key)


def fetch_adsbx(lat: float, lon: float, radius_km: float, user_agent: str, key: str) -> Any:
    """Aircraft within the radius of the point, from ADS-B Exchange's Community API (RapidAPI), with the user's key."""
    if not key:
        raise AdsbError("no API key")
    return _get(ADSBX.format(lat=lat, lon=lon, nm=online_radius_nm(radius_km)), user_agent,
                headers={"x-rapidapi-key": key, "x-rapidapi-host": ADSBX_HOST})


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def parse(payload: Any, now: float) -> list[dict[str, Any]]:
    """The aircraft with a position in a receiver's aircraft.json, the original dump1090's data.json, or an
    adsb.fi / airplanes.live / ADS-B Exchange answer."""
    if isinstance(payload, list):  # the original dump1090 (antirez's): a bare list, its own field names
        return _dump1090(payload, now)
    if not isinstance(payload, dict):
        raise AdsbError("unexpected answer")
    items = payload.get("aircraft") if isinstance(payload.get("aircraft"), list) else payload.get("ac")
    if items is None:
        if payload.get("msg") and payload.get("msg") != "No error":
            raise AdsbError(str(payload["msg"])[:200])
        items = []
    if not isinstance(items, list):
        raise AdsbError("unexpected answer")
    out = []
    for a in items:
        if not isinstance(a, dict):
            continue
        hexid = str(a.get("hex") or "").strip().lower().lstrip("~")  # ~: a TIS-B address, not an ICAO one
        lat, lon = _num(a.get("lat")), _num(a.get("lon"))
        if not hexid or lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        seen = _num(a.get("seen_pos"))
        seen = _num(a.get("seen")) if seen is None else seen
        seen = max(0.0, seen or 0.0)
        if seen > DROP_SECONDS:
            continue
        alt = a.get("alt_baro")
        ground = alt == "ground"
        altitude = None if ground else _num(alt)
        if altitude is None and not ground:
            altitude = _num(a.get("alt_geom"))
        track = _num(a.get("track"))
        if track is None:
            track = _num(a.get("true_heading"))
        if track is None:
            track = _num(a.get("mag_heading"))
        rate = _num(a.get("baro_rate"))
        squawk = str(a.get("squawk") or "").strip()
        emergency = str(a.get("emergency") or "").strip().lower()
        us = faa.lookup(hexid)  # a US-registered aircraft: its make, model and kind from the FAA's registry
        out.append({
            "hex": hexid,
            "flight": str(a.get("flight") or "").strip().upper(),
            "reg": str(a.get("r") or "").strip().upper() or faa.n_number(hexid),  # N-numbers follow the address
            "model": " ".join(us[:2]).strip() if us else "",
            "model_name": us[1] if us else "",  # the model alone, for the tag
            "faa_type": us[2] if us else "",
            "type": str(a.get("t") or "").strip().upper(),
            "lat": lat, "lon": lon,
            "alt": altitude, "ground": ground,
            "speed": _num(a.get("gs")),  # knots over the ground
            "track": None if track is None else track % 360,
            "rate": _num(a.get("geom_rate")) if rate is None else rate,  # feet a minute
            "squawk": squawk,
            "emergency": "" if emergency in ("", "none") else emergency,
            "category": str(a.get("category") or "").strip().upper(),
            "time": now - seen,  # when its position was last heard
        })
    return out


def _dump1090(items: list[Any], now: float) -> list[dict[str, Any]]:
    """The original dump1090's /data.json: [{"hex", "flight", "lat", "lon", "altitude" (ft), "track", "speed" (kt)}].
    No squawk and no age (it forgets an aircraft a minute after its last message); altitude 0 means not heard yet."""
    readsb = []
    for a in items:
        if isinstance(a, dict) and (_num(a.get("lat")) or _num(a.get("lon"))):  # 0, 0: no position yet
            alt = _num(a.get("altitude"))
            readsb.append({"hex": a.get("hex"), "flight": a.get("flight"), "lat": a.get("lat"), "lon": a.get("lon"),
                           "alt_baro": alt or None, "gs": a.get("speed"), "track": a.get("track")})
    return parse({"aircraft": readsb}, now)


def name(ac: dict[str, Any]) -> str:
    """How an aircraft is called on the map: its flight, else its registration, else its ICAO address."""
    return ac.get("flight") or ac.get("reg") or ac["hex"].upper()


# which picture an aircraft gets: its ADS-B emitter category first (DO-260B: A7 rotorcraft, B1 glider/sailplane,
# B2 lighter than air), else the FAA registry's kind of a US aircraft (faa.py), else its ICAO type designator's
# generic codes (the online services send it)
KIND_BY_CATEGORY = {"A7": "helicopter", "B1": "glider", "B2": "balloon"}
KIND_BY_TYPE = {"GLID": "glider", "BALL": "balloon", "SHIP": "balloon", "GYRO": "helicopter"}


MONITOR_SECONDS = 30  # the frame monitor: a line when an aircraft is first heard, then at most this often


def monitor_line(ac: dict[str, Any]) -> str:
    """One aircraft for the frame monitor: '[ADS-B] 4B1234 SWR123 · HB-JXA · A320 · FL350 ↑ · 450 kt · 270° ·
    47.12345,8.12345 · 1000', an emergency squawk marked."""
    parts = [adsb_id for adsb_id in (ac.get("flight"), ac.get("reg"), ac.get("type") or ac.get("model")) if adsb_id]
    parts.append(tag(ac, {"altitude", "speed", "track"}))
    parts.append(f"{ac['lat']:.5f},{ac['lon']:.5f}")
    if ac.get("squawk"):
        parts.append(ac["squawk"])
    if emergency(ac):
        parts.append(f"⚠ {emergency(ac).upper()}")
    return f"[ADS-B] {ac['hex'].upper()} " + " · ".join(p for p in parts if p)


def is_adsb(line: str) -> bool:
    """An ADS-B aircraft: 'HH:MM:SS << [ADS-B] 4B1234 ...'."""
    return line[12:20] == "[ADS-B] "


def merge_monitor(frames: list[str], aircraft: list[str], now: float | None = None) -> list[str]:
    """The frames and the aircraft's lines (each list in order) in one, by the clock time each line starts with;
    a time later than now is from yesterday. The same second: the frame first."""
    tm = time.localtime(time.time() if now is None else now)
    today = tm.tm_hour * 3600 + tm.tm_min * 60 + tm.tm_sec

    def when(line: str) -> int:
        try:
            t = int(line[0:2]) * 3600 + int(line[3:5]) * 60 + int(line[6:8])
        except ValueError:
            return today
        return t - 86400 if t > today + 60 else t

    out, i, j = [], 0, 0
    while i < len(frames) and j < len(aircraft):
        if when(aircraft[j]) < when(frames[i]):
            out.append(aircraft[j])
            j += 1
        else:
            out.append(frames[i])
            i += 1
    return out + frames[i:] + aircraft[j:]


def kind(ac: dict[str, Any]) -> str:
    """"plane", "helicopter", "glider" or "balloon": how the aircraft is drawn."""
    return (KIND_BY_CATEGORY.get(ac.get("category") or "") or faa.kind(ac.get("faa_type") or "")
            or KIND_BY_TYPE.get(ac.get("type") or "") or "plane")


def emergency(ac: dict[str, Any]) -> str:
    """'hijack', 'radio', 'emergency' (squawk 7500, 7600, 7700) or another emergency it reports; '' if none."""
    return EMERGENCY_SQUAWKS.get(ac.get("squawk") or "", "") or ac.get("emergency") or ""


def altitude_text(ac: dict[str, Any]) -> str:
    if ac.get("ground"):
        return "GND"
    alt = ac.get("alt")
    if alt is None:
        return ""
    if alt >= 18000:  # the flight levels (above the US transition altitude; Europe's is lower, but FL is understood)
        return f"FL{round(alt / 100):03d}"
    return f"{round(alt / 100) * 100:,} ft".replace(",", " ")


# what the small second line under an aircraft's name may say (Settings › ADS-B aircraft › Aircraft tags), in order
TAG_FIELDS = ("altitude", "speed", "track", "reg", "type", "squawk", "age")
DEFAULT_TAGS = "altitude,speed"


def tag_fields(text: str | None) -> set[str]:
    return {f for f in (text or "").replace(" ", "").split(",") if f in TAG_FIELDS}


def tag_joined(fields: set[str]) -> str:
    return ",".join(f for f in TAG_FIELDS if f in fields)


def tag(ac: dict[str, Any], fields: set[str] | None = None, now: float | None = None) -> str:
    """The small second line under the name: the chosen fields the aircraft's source sent (altitude with ↑/↓ when
    climbing or descending, speed, heading, registration when the name is the flight, type or model, squawk, how
    long ago heard)."""
    fields = tag_fields(DEFAULT_TAGS) if fields is None else fields
    parts = []
    if "altitude" in fields:
        alt = altitude_text(ac)
        if alt:
            rate = ac.get("rate") or 0
            parts.append(alt + (" ↑" if rate > 300 else " ↓" if rate < -300 else ""))
    if "speed" in fields and ac.get("speed") is not None and not ac.get("ground"):
        parts.append(f"{round(ac['speed'])} kt")
    if "track" in fields and ac.get("track") is not None and not ac.get("ground"):
        parts.append(f"{round(ac['track']) % 360:03d}°")
    if "reg" in fields and ac.get("reg") and ac["reg"] != name(ac):
        parts.append(ac["reg"])
    if "type" in fields and (ac.get("type") or ac.get("model_name")):
        parts.append(ac.get("type") or ac["model_name"])
    if "squawk" in fields and ac.get("squawk") and not emergency(ac):  # an emergency's squawk leads the line anyway
        parts.append(ac["squawk"])
    if "age" in fields and now is not None and ac.get("time"):
        age = now - ac["time"]
        if age >= 10:  # in steps, so the tag is not redrawn every second
            parts.append(f"{int(age // 10) * 10} s" if age < 60 else f"{int(age // 60)} min")
    return " · ".join(parts)


# colours by altitude (the usual tar1090 look: low warm, high cold), the ground grey
# altitude (ft) → hue, in between straight lines: orange low, yellow, green, cyan, blue, violet, pink high (the scale
# the tar1090 / ADS-B Exchange maps use, stopped short of red, which is kept for the emergency squawks)
ALTITUDE_HUES = ((0, 20.0), (2000, 32.5), (4000, 43.0), (6000, 54.0), (8000, 72.0), (9000, 85.0), (11000, 140.0),
                 (40000, 300.0), (51000, 330.0))
LEGEND_TICKS = (0, 2000, 4000, 6000, 8000, 10000, 20000, 30000, 40000, 50000)  # spaced evenly under the bar
GROUND_COLOR = "#757575"
EMERGENCY_COLOR = "#D32F2F"


def altitude_color(alt: float | None, ground: bool = False) -> str:
    """The colour of an altitude (ft); on the ground or not known: grey. In 250 ft steps (fewer redraws)."""
    if ground or alt is None:
        return GROUND_COLOR
    alt = round(max(0.0, alt) / 250) * 250
    hue = ALTITUDE_HUES[-1][1]
    for (a1, h1), (a2, h2) in zip(ALTITUDE_HUES, ALTITUDE_HUES[1:]):
        if alt <= a2:
            hue = h1 + (h2 - h1) * (alt - a1) / (a2 - a1)
            break
    r, g, b = colorsys.hls_to_rgb(hue / 360, 0.47, 0.88)
    return f"#{round(r * 255):02X}{round(g * 255):02X}{round(b * 255):02X}"


def color(ac: dict[str, Any]) -> str:
    if emergency(ac):
        return EMERGENCY_COLOR
    return altitude_color(ac.get("alt"), bool(ac.get("ground")))


def legend_stops(per_step: int = 4) -> list[tuple[float, str]]:
    """The legend bar's gradient: (where along the bar 0…1, colour), the ticks spaced evenly as on the bar."""
    steps = len(LEGEND_TICKS) - 1
    out = []
    for i in range(steps):
        a1, a2 = LEGEND_TICKS[i], LEGEND_TICKS[i + 1]
        for j in range(per_step):
            out.append(((i + j / per_step) / steps, altitude_color(a1 + (a2 - a1) * j / per_step)))
    out.append((1.0, altitude_color(LEGEND_TICKS[-1])))
    return out


def legend_label(ft_: int) -> str:
    return "0" if not ft_ else f"{ft_ // 1000}k" + ("+" if ft_ == LEGEND_TICKS[-1] else "")


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(h)))


class Aircraft:
    """The aircraft heard lately, by ICAO address, each with a short trail. Kept apart from the APRS stations."""

    def __init__(self) -> None:
        self.aircraft: dict[str, dict[str, Any]] = {}
        self.error = ""
        self.updated = 0.0  # when the last good answer came
        self.wanted_at = 0.0  # monotonic: when the map last asked for aircraft
        self.wanted_where: tuple[float, float] | None = None  # the middle of the map then
        self.local_url = ""  # the receiver's address that answered
        self.trying = False  # a question is out, its answer not here yet
        self.next_try_at: float | None = None  # after a failure: time.time() of the next question

    def retry_in(self) -> int | None:
        """Whole seconds to the next question after a failure, as the TNC's; None while asking or answered."""
        if self.trying or self.next_try_at is None:
            return None
        return max(0, round(self.next_try_at - time.time()))

    def want(self, lat: float, lon: float) -> None:
        self.wanted_at = time.monotonic()
        self.wanted_where = (lat, lon)

    def wanted(self) -> bool:
        return time.monotonic() - self.wanted_at < IDLE_SECONDS

    def update(self, found: list[dict[str, Any]], now: float) -> None:
        for ac in found:
            old = self.aircraft.get(ac["hex"])
            if old and ac["time"] < old["time"]:
                continue  # an older answer than what we have
            trail = old["trail"] if old else []
            # where it was and how high (the trail is coloured by the altitude flown there)
            point = (ac["time"], ac["lat"], ac["lon"], ac.get("alt"), bool(ac.get("ground")))
            if not trail or (trail[-1][1], trail[-1][2]) != point[1:3]:
                trail.append(point)
            ac["trail"] = trail
            self.aircraft[ac["hex"]] = ac
        self.expire(now)
        self.updated = now
        self.error = ""

    def keep_within(self, lat: float, lon: float, km: float) -> None:
        """Only those in this circle stay: the ones flown out of it, or left behind as its middle moved, go at once."""
        for key in [k for k, ac in self.aircraft.items() if distance_km(lat, lon, ac["lat"], ac["lon"]) > km]:
            del self.aircraft[key]

    def expire(self, now: float) -> None:
        for key in [k for k, ac in self.aircraft.items() if now - ac["time"] > DROP_SECONDS]:
            del self.aircraft[key]
        for ac in self.aircraft.values():
            trail = ac["trail"]
            while trail and now - trail[0][0] > TRAIL_SECONDS:
                trail.pop(0)
            if len(trail) > TRAIL_POINTS:
                del trail[: len(trail) - TRAIL_POINTS]

    def clear(self) -> None:
        self.aircraft.clear()
        self.error = ""
        self.updated = 0.0
        self.local_url = ""
        self.next_try_at = None


def _ident(text: str) -> str:
    return _ID.sub("", (text or "").upper())


def aprs_index(entries: Any, now: float) -> dict[str, list[dict[str, Any]]]:
    """The APRS stations (and objects) heard lately that may be an aircraft, by what they would match:
    an OGN/FLARM call's ICAO address ("hex:4b1234"), or the callsign without SSID ("N12345")."""
    out: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        if e.get("latitude") is None or e.get("longitude") is None:
            continue
        if now - (e.get("last_heard") or 0) > MATCH_MINUTES * 60:
            continue
        call = str(e.get("call") or "").upper()
        base = call.split("-")[0]
        m = _OGN.match(base)
        if m:
            out.setdefault("hex:" + m.group(1).lower(), []).append(e)
        key = _ident(base)
        if key:
            out.setdefault(key, []).append(e)
    return out


def _looks_airborne(e: dict[str, Any]) -> bool:
    call = str(e.get("call") or "")
    return f"{e.get('symbol_table') or '/'}{e.get('symbol') or ''}" in AIRCRAFT_SYMBOLS or call.endswith("-11")


def aprs_match(ac: dict[str, Any], index: dict[str, list[dict[str, Any]]]) -> str | None:
    """The APRS station that is this aircraft, if one is heard: then the map shows the station, not the aircraft.
    An OGN/FLARM call with its ICAO address always matches. A callsign equal to its flight or registration
    matches only when the station says it flies (an aircraft or balloon symbol, SSID -11) or is near it:
    a US callsign may look just like an N-number registration."""
    for e in index.get("hex:" + ac["hex"], ()):
        return e["call"]
    for key in {_ident(ac.get("flight", "")), _ident(ac.get("reg", ""))} - {""}:
        for e in index.get(key, ()):
            if _looks_airborne(e) or distance_km(ac["lat"], ac["lon"], e["latitude"], e["longitude"]) <= MATCH_KM:
                return e["call"]
    return None
