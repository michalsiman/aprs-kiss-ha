"""A station's weather and telemetry over the last day, for the graphs in its details.

Kept in the station's own entry (``wx_hist``, ``tel_hist``, ``tel_def``), so it is saved and restored with the
stations heard (a day) and goes with the station when it is forgotten. One point at most every few minutes:
a weather station sends every 5–10 minutes, and a day of such points is a few hundred numbers.

Telemetry (APRS 1.01 ch. 13): "T#seq,a1,a2,a3,a4,a5,bbbbbbbb", or base-91 in a position's comment ("|ss1122|",
read by aprslib). The station names its channels with PARM./UNIT./EQNS. messages it sends to itself.
"""

from __future__ import annotations

import re
from typing import Any

KEEP_SECONDS = 24 * 3600
MIN_GAP = 4 * 60  # a new point no sooner than this after the last one (copies, bursts); the last one is updated
MAX_POINTS = 400

# what a weather point holds, in this order (the units as aprslib gives them: °C, %, hPa, m/s, mm)
WX_KEYS = ("temperature", "humidity", "pressure", "wind_speed", "wind_gust", "rain_1h")

_T = re.compile(r"^T#\s*(\w{1,3})\s*,(.*)$")


def parse_t(text: str) -> tuple[list[float | None], str] | None:
    """A "T#" telemetry report: its five analog values (None where empty) and its eight bits, or None."""
    m = _T.match((text or "").strip())
    if not m:
        return None
    parts = [p.strip() for p in m.group(2).split(",")]
    values: list[float | None] = []
    for p in parts[:5]:
        try:
            values.append(float(p) if p else None)
        except ValueError:
            return None
    if not any(v is not None for v in values):
        return None
    values += [None] * (5 - len(values))
    bits = parts[5] if len(parts) > 5 and re.fullmatch(r"[01]{1,8}", parts[5]) else ""
    return values, bits


def _add(series: list, now: float, point: list) -> None:
    while series and now - series[0][0] > KEEP_SECONDS:
        series.pop(0)
    if series and now - series[-1][0] < MIN_GAP:
        series[-1] = [series[-1][0]] + point[1:]  # the newest says it best, in the same slot
    else:
        series.append(point)
    del series[:-MAX_POINTS]


def note_weather(entry: dict[str, Any], weather: dict[str, Any], now: float) -> None:
    point = [round(now)] + [_number(weather.get(k)) for k in WX_KEYS]
    if any(v is not None for v in point[1:]):
        _add(entry.setdefault("wx_hist", []), now, point)


def note_telemetry(entry: dict[str, Any], values: list, bits: str, now: float) -> None:
    point = [round(now)] + [_number(v) for v in list(values)[:5]] + [bits or ""]
    _add(entry.setdefault("tel_hist", []), now, point)


def note_definition(entry: dict[str, Any], packet: dict[str, Any]) -> None:
    """PARM./UNIT./EQNS. (aprslib: tPARM, tUNIT, tEQNS): the channels' names, units and equations."""
    d = entry.setdefault("tel_def", {})
    if isinstance(packet.get("tPARM"), list):
        d["parm"] = [str(x) for x in packet["tPARM"]][:13]
    if isinstance(packet.get("tUNIT"), list):
        d["unit"] = [str(x) for x in packet["tUNIT"]][:13]
    if isinstance(packet.get("tEQNS"), list):
        eqns = []
        for e in packet["tEQNS"][:5]:
            try:
                a, b, c = (float(x) for x in e)
            except (TypeError, ValueError):
                a, b, c = 0.0, 1.0, 0.0
            eqns.append([a, b, c])
        d["eqns"] = eqns


def _number(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def weather_series(entry: dict[str, Any], now: float) -> dict[str, list[tuple[float, float]]]:
    """Each weather quantity the station sent in the last day: [(time, value)], only those with two points."""
    out: dict[str, list[tuple[float, float]]] = {}
    rows = [r for r in entry.get("wx_hist") or () if isinstance(r, list) and now - r[0] <= KEEP_SECONDS]
    for i, key in enumerate(WX_KEYS, start=1):
        points = [(r[0], r[i]) for r in rows if len(r) > i and r[i] is not None]
        if len(points) >= 2:
            out[key] = points
    return out


def telemetry_series(entry: dict[str, Any], now: float) -> list[dict[str, Any]]:
    """The analog channels of the last day: [{"name", "unit", "points": [(time, value)]}], the station's own
    names, units and equations (a·x² + b·x + c) when it sent them; only channels with two points that vary or
    are named."""
    d = entry.get("tel_def") or {}
    names, units, eqns = d.get("parm") or [], d.get("unit") or [], d.get("eqns") or []
    rows = [r for r in entry.get("tel_hist") or () if isinstance(r, list) and now - r[0] <= KEEP_SECONDS]
    out = []
    for ch in range(5):
        a, b, c = eqns[ch] if ch < len(eqns) else (0.0, 1.0, 0.0)
        points = [(r[0], a * r[ch + 1] ** 2 + b * r[ch + 1] + c) for r in rows
                  if len(r) > ch + 1 and r[ch + 1] is not None]
        name = names[ch].strip() if ch < len(names) else ""
        if len(points) < 2 or (not name and len({round(v, 6) for _t, v in points}) < 2):
            continue
        out.append({"name": name or f"A{ch + 1}", "unit": units[ch].strip() if ch < len(units) else "",
                    "points": points})
    return out
