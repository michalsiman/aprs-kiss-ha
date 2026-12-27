"""Station profiles: one callsign and as many profiles as wanted, each with a name, an SSID and its own
symbol (Home OK1ABC with a house, Mobile OK1ABC-9 a car, Walking OK1ABC-9 a person). Several may share an
SSID: only one is active at a time, so they never send together, and to others switching between them only
changes what the profile changes. The active one's SSID and symbol are also in `callsign` and `symbol`,
so the rest of the app does not need to know about profiles.

Stored in Config.profiles as JSON: [{"name": "Mobile", "ssid": 9, "symbol": "/>", "comment": "…"}, …], the
active one in Config.profile. Nothing stored (a new installation): the one profile is what the first start
asked for (callsign and symbol). A profile without a name (from before names, or left empty) is named after
its callsign, e.g. "OK1ABC-9".

Each profile also has its own (OWN): the position comment; where the position comes from (`gps_source`:
"manual", a fixed position typed in or picked on the map, or "gps"); how it goes out with the tracker off
(`send`: nothing by itself, or the beacon every few minutes) and while the tracker runs (`tracker_mode`: a fixed
interval, or SmartBeaconing and how we move); whether switching to the profile starts the tracker
(`tracker_start`); and the position format (plain, compressed, Mic-E with its status). Settings saved before
start with what was in use then: `send` used to be "tracker" too, that is now "off" with `tracker_start`. Which
GPS that is (Config.gps_type: the phone's, a USB module, gpsd) with its port, and the privacy settings stay one
for all (Settings › My Location).

The active profile's values are also in the plain settings (beacon_minutes, mic_e, gps_source, latitude, …),
so the rest of the app does not need to know about profiles. Two are not stored in the profiles: whether the
tracker runs right now (switching to a profile starts or stops it as its `tracker_start` says; the top bar's button
still does in between) and a Mic-E EMERGENCY, which stays on across a switch until it is ended.
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from .aprs import MIC_E_STATUS
from .tracker import load_types

if TYPE_CHECKING:
    from .config import Config

COMMENT_MAX = 43
NAME_MAX = 20
# what each profile has of its own besides the SSID and symbol (the tracker's interval when standing
# still stays one for all): see the module's description
OWN = ("comment", "send", "beacon_minutes", "tracker_mode", "tracker_minutes", "tracker_profile",
       "tracker_start", "pos_format", "mic_e_status", "gps_source", "latitude", "longitude")
SENDS = ("off", "beacon")  # with the tracker off: nothing by itself, the beacon
TRACKER_MODES = ("fixed", "smart")
FORMATS = ("plain", "compressed", "mic_e")
STATUSES = tuple(k for k in MIC_E_STATUS if k != "emergency")  # EMERGENCY is for all profiles, never stored
SOURCES = ("manual", "gps")  # a fixed position, or the GPS (which one: Config.gps_type)
GPS_TYPES = ("phone", "usb", "gpsd")
BEACON_MIN, BEACON_MAX, BEACON_DEFAULT = 10, 1440, 30  # minutes (config.MIN_BEACON_MINUTES is the same 10)


def split_call(callsign: str) -> tuple[str, int]:
    base, _, ssid = (callsign or "").strip().upper().partition("-")
    try:
        return base, int(ssid) if ssid else 0
    except ValueError:
        return base, 0


def full_call(base: str, ssid: int) -> str:
    return f"{base}-{ssid}" if base and ssid else base


def load(conf: Config) -> list[dict[str, Any]]:
    """The profiles; without any saved, the one the settings have (callsign's SSID and symbol)."""
    out: list[dict[str, Any]] = []
    try:
        raw = json.loads(conf.profiles) if conf.profiles else []
    except ValueError:
        raw = []
    travel = load_types(conf.tracker_types)
    for p in raw if isinstance(raw, list) else []:
        try:
            ssid, symbol = int(p.get("ssid", 0)), str(p.get("symbol") or "/-")
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 <= ssid <= 15 and len(symbol) == 2:
            item = {"ssid": ssid, "symbol": symbol}
            name = p.get("name").strip()[:NAME_MAX] if isinstance(p.get("name"), str) else ""
            if name:
                item = {"name": name, **item}
            if isinstance(p.get("comment"), str):
                item["comment"] = p["comment"][:COMMENT_MAX]
            if p.get("tracker_mode") in TRACKER_MODES:
                item["tracker_mode"] = p["tracker_mode"]
            if isinstance(p.get("tracker_minutes"), int) and 1 <= p["tracker_minutes"] <= 60:
                item["tracker_minutes"] = p["tracker_minutes"]
            if isinstance(p.get("tracker_profile"), str) and p["tracker_profile"] in travel:
                item["tracker_profile"] = p["tracker_profile"]
            if p.get("send") in SENDS:
                item["send"], item["tracker_start"] = p["send"], p.get("tracker_start") is True
            elif p.get("send") == "tracker":  # saved before: the tracker was one of its ways of sending
                item["send"], item["tracker_start"] = "off", True
            if isinstance(p.get("beacon_minutes"), int) and not isinstance(p["beacon_minutes"], bool):
                item["beacon_minutes"] = min(BEACON_MAX, max(BEACON_MIN, p["beacon_minutes"]))
            if p.get("pos_format") in FORMATS:
                item["pos_format"] = p["pos_format"]
            if p.get("mic_e_status") in STATUSES:
                item["mic_e_status"] = p["mic_e_status"]
            if p.get("gps_source") in (*SOURCES, *GPS_TYPES):  # saved before: which GPS
                item["gps_source"] = _source(p["gps_source"])
            lat, lon = _coord(p.get("latitude"), 90), _coord(p.get("longitude"), 180)
            if lat is not None and lon is not None:
                item["latitude"], item["longitude"] = lat, lon
            out.append(item)
    if not out:
        out = [{"ssid": split_call(conf.callsign)[1], "symbol": conf.symbol or "/-"}]
    base = split_call(conf.callsign)[0]
    for item in out:
        if not item.get("name") and base:
            item["name"] = full_call(base, item["ssid"])
    return out


def _source(value: Any) -> str:
    return "gps" if value in ("gps", *GPS_TYPES) else "manual"


def _coord(value: Any, limit: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and abs(value) <= limit else None


def dump(items: list[dict[str, Any]]) -> str:
    out = []
    for p in items:
        name = (p.get("name") or "").strip()[:NAME_MAX]
        out.append({**({"name": name} if name else {}), "ssid": int(p["ssid"]), "symbol": p["symbol"],
                    **{k: p[k] for k in OWN if p.get(k) is not None}})
    return json.dumps(out, ensure_ascii=False)


def _current(conf: Config) -> dict[str, Any]:
    """What the plain settings say now: what profiles saved before had in common (they start with it)."""
    beacon = int(conf.beacon_minutes or 0)
    status = conf.mic_e_status if conf.mic_e_status in STATUSES else "en_route"
    return {"comment": (conf.comment or "")[:COMMENT_MAX],
            "send": "beacon" if beacon else "off", "tracker_start": bool(conf.tracker_on and not beacon),
            "beacon_minutes": min(BEACON_MAX, max(BEACON_MIN, beacon)) if beacon else BEACON_DEFAULT,
            "tracker_mode": conf.tracker_mode if conf.tracker_mode in TRACKER_MODES else "fixed",
            "tracker_minutes": min(60, max(1, int(conf.tracker_minutes or 2))),
            "tracker_profile": conf.tracker_profile if conf.tracker_profile in load_types(conf.tracker_types) else "car",
            "pos_format": "mic_e" if conf.mic_e else "compressed" if conf.compressed else "plain",
            "mic_e_status": status,
            "gps_source": _source(conf.gps_source),
            "latitude": conf.latitude, "longitude": conf.longitude}


def _apply(conf: Config, active: dict[str, Any]) -> None:
    """The plain settings as the active profile says (an EMERGENCY going on stays)."""
    conf.comment = active["comment"]
    conf.beacon_minutes = active["beacon_minutes"] if active["send"] == "beacon" else 0
    conf.tracker_mode, conf.tracker_minutes = active["tracker_mode"], active["tracker_minutes"]
    conf.tracker_profile = active["tracker_profile"]
    conf.mic_e, conf.compressed = active["pos_format"] == "mic_e", active["pos_format"] == "compressed"
    if conf.mic_e_status != "emergency":
        conf.mic_e_status = active["mic_e_status"]
    gps = active["gps_source"] == "gps" and conf.gps_type in GPS_TYPES
    conf.gps_source = conf.gps_type if gps else "manual"
    conf.latitude, conf.longitude = active.get("latitude"), active.get("longitude")


def label(p: dict[str, Any], base: str) -> str:
    """What a profile is called: its name, or (none, and no callsign yet to name it after) its callsign."""
    return p.get("name") or full_call(base, int(p["ssid"]))


def renamed(name: str, old_call: str, new_call: str) -> str:
    """A profile's name after its callsign changed: empty, or still the callsign it was named after, it
    follows the new one; a name the user gave stays."""
    name = (name or "").strip()
    return new_call if not name or name.upper() == (old_call or "").upper() else name


def normalize(conf: Config) -> None:
    """callsign and symbol are the active profile's (called by Config.validate)."""
    items = load(conf)
    if not 0 <= conf.profile < len(items):
        conf.profile = 0
    if len(items) == 1 and not conf.profiles:
        return  # nobody made profiles: the settings as they are
    if conf.gps_type not in GPS_TYPES:  # saved before there was one GPS for all: the one a profile used
        try:
            raw = json.loads(conf.profiles)
        except ValueError:
            raw = []
        conf.gps_type = next((p.get("gps_source") for p in raw if isinstance(raw, list) and isinstance(p, dict)
                              and p.get("gps_source") in GPS_TYPES), "")
    base, _ssid = split_call(conf.callsign)
    current = _current(conf)
    for p in items:  # older settings: every profile starts with what was used so far
        if "send" not in p and "latitude" not in p:  # saved before profiles had their own position
            p["latitude"], p["longitude"] = current["latitude"], current["longitude"]
        for k in OWN:
            if k not in ("latitude", "longitude"):  # none typed in (a GPS profile): stays none
                p.setdefault(k, current[k])
    active = items[conf.profile]
    conf.callsign = full_call(base, active["ssid"])
    conf.symbol = active["symbol"]
    _apply(conf, active)
    conf.profiles = dump(items)


def switch(conf: Config, index: int) -> Config:
    """A copy of the settings with another profile active: the tracker starts or stops as it says (starts);
    an EMERGENCY going on stays on."""
    items = load(conf)
    if not 0 <= index < len(items):
        raise ValueError(index)
    new = replace(conf, profiles=dump(items), profile=index)
    normalize(new)
    new.tracker_on = starts(load(new)[index])
    return new


def starts(p: dict[str, Any]) -> bool:
    """Switching to this profile starts the tracker (which needs the GPS); otherwise it stops."""
    return bool(p.get("tracker_start")) and p.get("gps_source") == "gps"


def set_active(data: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """Settings as a dict (Config.to_dict) with these changed, in the active profile too (a position set on
    the map, an EMERGENCY ended): Config.validate takes the active profile's values over the plain ones."""
    if changes.get("gps_source") in GPS_TYPES:  # which GPS (for all); the profile: from the GPS
        changes["gps_type"] = changes["gps_source"]
    data.update(changes)
    try:
        items = json.loads(data.get("profiles") or "[]")
        index = int(data.get("profile") or 0)
    except (TypeError, ValueError):
        return data
    if isinstance(items, list) and 0 <= index < len(items) and isinstance(items[index], dict):
        own = {k: v for k, v in changes.items() if k in OWN}
        if "gps_source" in own:
            own["gps_source"] = _source(own["gps_source"])
        if "mic_e_status" in own and own["mic_e_status"] not in STATUSES:
            del own["mic_e_status"]  # EMERGENCY: not the profile's own
        items[index].update(own)
        data["profiles"] = json.dumps(items, ensure_ascii=False)
    return data


def fix_sources(data: dict[str, Any], mobile: bool) -> dict[str, Any]:
    """Settings as a dict with the GPS and each profile's position source as this device can use them: a
    phone has only its own GPS (and, with nothing typed in, uses it unless switched off in the top bar), a
    computer no phone GPS (settings copied from a phone: the position typed in, a USB GPS offered for the GPS)."""
    kind = data.get("gps_type") if data.get("gps_type") in GPS_TYPES else \
        data.get("gps_source") if data.get("gps_source") in GPS_TYPES else ""
    lost = bool(kind) and (kind != "phone") == mobile  # this device has no such GPS
    data["gps_type"] = "phone" if mobile else "usb" if kind in ("phone", "") else kind
    has = data.get("latitude") is not None and data.get("longitude") is not None

    def fix(source: str, has_position: bool) -> str:
        source = "manual" if lost or source not in ("gps", *GPS_TYPES) else "gps"
        return "gps" if mobile and source == "manual" and not has_position and not data.get("gps_off") else source

    source = fix(data.get("gps_source") or "manual", has)
    data["gps_source"] = data["gps_type"] if source == "gps" else "manual"
    try:
        items = json.loads(data.get("profiles") or "[]")
    except ValueError:
        return data
    if isinstance(items, list) and items:
        for p in items:
            if isinstance(p, dict):
                if "send" not in p and "latitude" not in p:  # saved before: it gets the plain position (normalize)
                    mine = has
                else:
                    mine = p.get("latitude") is not None and p.get("longitude") is not None
                p["gps_source"] = fix(p.get("gps_source") or source, mine)
        data["profiles"] = json.dumps(items, ensure_ascii=False)
    return data
