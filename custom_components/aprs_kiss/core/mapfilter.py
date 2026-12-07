"""Which stations the map and the station list show: a filter both share (the filter button on either screen).

Sources (sources_of): where a station was heard. A station is shown while any of its sources is shown.
- rf: by the radio (the TNC), directly or through digipeaters;
- igate: by the radio, as relayed by an iGate or gateway (third-party traffic);
- is: on APRS-IS (shown or hidden by Config.show_internet, the internet button);
- tak_net: a TAK user on the network (ATAK, WinTAK, iTAK);
- tak_rf: a TAK user over the radio (TAK, UV-CORE).

Types (type_of): what a station is, exactly one each, so hiding a type is predictable. The first that fits:
- road ("Warnings"): traffic incidents and road trouble (crash, emergency, work zone, flooding, fog, snow and
  ice), mostly objects put on APRS-IS by traffic-info gateways; and the weather service's warnings drawn as an
  area (a multiline object: a tornado, a storm, a flood) – a storm's object reports the storm's motion, and is
  not a moving station;
- weather: weather stations (a weather report, or the weather symbol);
- repeater: repeaters (the repeater symbol, or a frequency with offset or tone; see repeater.py);
- digi: digipeaters and iGates / gateways (their symbols);
- moving: stations that moved in the last MOVING_SECONDS, or report a speed lately;
- other: everything else (homes, fixed stations, events…).
TAK users have no type: only their source hides them.

APRS objects (places under names of their own: repeaters, events, meeting points…, ours too) can be hidden
altogether (objects=False), whatever their type.

All shown by default: Config.hidden_sources and Config.hidden_types list what is hidden. (Before, the map had
"show only these kinds", Config.map_filters: from_kinds turns such a saved choice into hidden types.)

And how far (in_reach): stations heard on the radio up to RF_KM (0 = no limit, the default); stations
only from the internet up to the APRS-IS radius (the server is asked for that area too). An area (a weather
warning's polygon) is shown however far it is: the weather service's warnings are worth seeing wherever they are.
"""

from __future__ import annotations

from typing import Any

from .repeater import is_repeater
from .tracker import distance_m

KINDS = ("weather", "moving", "repeater", "road")  # the old "show only these" choice (Config.map_filters)
TYPES = ("road", "weather", "repeater", "digi", "moving", "other")
SOURCES = ("rf", "igate", "is", "tak_net", "tak_rf")
HIDEABLE_SOURCES = ("rf", "igate", "tak_net", "tak_rf")  # "is" is Config.show_internet
MOVING_SECONDS = 10 * 60
MOVING_KMH = 3.0  # a reported speed above this, lately: it moves
IS_KM = (20, 50, 100)  # the map's choices for the APRS-IS radius
RF_KM = (20, 50, 100, 0)  # …and for stations heard on the radio (0 = no limit)

# symbol codes (alternate table, also with an overlay character)
ROAD_ALTERNATE = set("'!jw{*eB")
WEATHER_CODES = {"_"}  # weather station / weather site, either table
WEATHER_PRIMARY = {"W"}  # National Weather Service site
DIGI_CODES = {"#", "&"}  # digipeater; gateway / iGate (either table, also with an overlay character)


def _parse(value: str, known: tuple[str, ...]) -> set[str]:
    return {k for k in (value or "").replace(" ", "").split(",") if k in known}


def _join(chosen: set[str], known: tuple[str, ...]) -> str:
    return ",".join(k for k in known if k in chosen)


def parse(value: str) -> set[str]:
    return _parse(value, KINDS)


def join(kinds: set[str]) -> str:
    return _join(kinds, KINDS)


def parse_types(value: str) -> set[str]:
    return _parse(value, TYPES)


def join_types(types: set[str]) -> str:
    return _join(types, TYPES)


def parse_sources(value: str) -> set[str]:
    return _parse(value, HIDEABLE_SOURCES)


def join_sources(sources: set[str]) -> str:
    return _join(sources, HIDEABLE_SOURCES)


def from_kinds(kinds: set[str]) -> set[str]:
    """The old "show only these kinds" as hidden types: all the others (nothing chosen: nothing hidden)."""
    return set(TYPES) - kinds if kinds else set()


def _alternate(table: str | None) -> bool:
    return bool(table) and table != "/"  # "\" or an overlay character (a letter or digit)


def is_weather(entry: dict[str, Any]) -> bool:
    code, table = entry.get("symbol"), entry.get("symbol_table")
    if isinstance(entry.get("weather"), dict) and entry["weather"]:
        return True
    return code in WEATHER_CODES or (code in WEATHER_PRIMARY and table == "/") or (code == "W" and _alternate(table))


def is_road(entry: dict[str, Any]) -> bool:
    return _alternate(entry.get("symbol_table")) and (entry.get("symbol") or "") in ROAD_ALTERNATE


def is_warning_area(entry: dict[str, Any]) -> bool:
    """A weather warning with its area (an NWS server's multiline object): under Warnings, whatever its symbol."""
    return len((entry.get("shape") or {}).get("points") or ()) >= 2


def is_moving(entry: dict[str, Any], now: float, new_counts: bool = True) -> bool:
    """Moved lately (the track has a new place), or says it drives; or too new to know yet."""
    track = entry.get("track") or ()
    if len(track) >= 2 and now - track[-2][0] <= MOVING_SECONDS:
        return True  # it was still at the previous place a moment ago, and now is elsewhere
    recent = now - (entry.get("last_heard") or 0) <= MOVING_SECONDS
    if recent and (entry.get("speed") or 0) > MOVING_KMH and not entry.get("weather"):
        return True
    first = entry.get("first_heard")
    return new_counts and first is not None and now - first < MOVING_SECONDS  # not known yet: shown until it stays put


def is_digi(entry: dict[str, Any]) -> bool:
    return (entry.get("symbol") or "") in DIGI_CODES


def type_of(entry: dict[str, Any], now: float) -> str | None:
    """The station's one type (TYPES); None for a TAK user (no type: only its source hides it)."""
    if "tak" in entry:
        return None
    if is_road(entry) or is_warning_area(entry):
        return "road"
    if is_weather(entry):
        return "weather"
    if is_repeater(entry):
        return "repeater"
    if is_digi(entry):
        return "digi"
    if is_moving(entry, now, new_counts=False):  # a station heard a moment ago: other, until it moves
        return "moving"
    return "other"


def sources_of(entry: dict[str, Any]) -> set[str]:
    """Where the station was heard (SOURCES); a TAK user (a station list row with "tak") by its own."""
    if "tak" in entry:
        return {"tak_net" if entry["tak"].get("net") else "tak_rf"}
    found = set()
    if entry.get("last_rf"):
        found.add("igate" if entry.get("gated_by") else "rf")
    if entry.get("last_is"):
        found.add("is")
    return found or {"rf"}


def shown(entry: dict[str, Any], hidden_types: set[str], now: float, objects: bool = True) -> bool:
    """Not hidden by its type (nor as an object, when objects are hidden)."""
    if not objects and entry.get("object_of"):
        return False
    kind = type_of(entry, now)
    return kind is None or kind not in hidden_types


def source_shown(entry: dict[str, Any], hidden_sources: set[str], internet: bool = True) -> bool:
    """Heard at least one way that is shown (internet: Config.show_internet, the APRS-IS source)."""
    found = sources_of(entry)
    if not internet:
        found.discard("is")
    return bool(found - hidden_sources)


def in_reach(entry: dict[str, Any], here: tuple[float, float] | None, is_km: int, rf_km: int) -> bool:
    """Near enough to show: radio stations within rf_km, internet-only ones within is_km (0 = no limit).
    Where we are not known: all."""
    limit = rf_km if entry.get("last_rf") else is_km
    if not limit or here is None or entry.get("latitude") is None or entry.get("longitude") is None:
        return True
    if len((entry.get("shape") or {}).get("points") or ()) >= 3:
        return True  # an area (a weather warning's polygon): shown however far it is
    return distance_m(here[0], here[1], entry["latitude"], entry["longitude"]) <= limit * 1000
