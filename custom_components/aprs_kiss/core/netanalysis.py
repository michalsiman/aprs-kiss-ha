"""How the stations heard reach us: by radio alone (directly or through digipeaters) or with the internet on the way.

From our own station's point of view, from what we know of each station (when our radio and APRS-IS last had it,
and the path of its last packet):

  direct    our radio heard it with no digipeater
  digi      our radio heard it through one or more digipeaters
  rf_igate  our radio heard it, but sent out by an iGate from the internet (third party): the internet was on the way
  gated     only from APRS-IS, put there by an iGate that heard it by radio (qAR, qAo): on the air, not near us
  internet  only from APRS-IS, sent there by the station itself (qAC, TCPIP): never on the air

The first two would still reach us with the internet down: the "RF-only reach". To each of them we answer by the
digipeaters it came through, last first (reply_path).
"""

from __future__ import annotations

import csv
import io
import time
from typing import Any

from . import hearing

CATEGORIES = ("direct", "digi", "rf_igate", "gated", "internet")
RF_ONLY = ("direct", "digi")
PERIODS = (3600, 6 * 3600, 86400)  # the choices on the screen: 1 h, 6 h, 24 h
_GATED_Q = ("QAR", "QAO")


def _in(ts: Any, now: float, seconds: float | None) -> bool:
    return bool(ts) and (seconds is None or now - ts <= seconds)


def reply_path(digis: list[str]) -> str:
    """The path that should reach the station: its digipeaters the other way round; a digipeater known only by
    its alias ("(WIDE1)") makes it a WIDE path of as many hops."""
    if not digis:
        return ""
    if any(d.startswith("(") for d in digis):
        return "WIDE1-1" if len(digis) == 1 else f"WIDE1-1,WIDE2-{min(len(digis) - 1, 2)}"
    return ",".join(reversed(digis))


def classify(entry: dict[str, Any], now: float | None = None, seconds: float | None = None) -> dict[str, Any] | None:
    """One station's row, or None when nothing was heard of it in the time (or it is an object, a place)."""
    now = time.time() if now is None else now
    if entry.get("object_of"):
        return None
    rf = _in(entry.get("last_rf"), now, seconds)
    is_ = _in(entry.get("last_is"), now, seconds)
    if not rf and not is_:
        return None
    path = [str(p) for p in entry.get("path") or ()]
    row: dict[str, Any] = {"call": entry["call"], "hops": 0, "digis": [], "igate": None, "reply_path": "",
                           "also_internet": rf and is_, "last_rf": entry.get("last_rf") if rf else None,
                           "last_is": entry.get("last_is") if is_ else None, "last_heard": entry.get("last_heard"),
                           "lat": entry.get("latitude"), "lon": entry.get("longitude"), "path": ",".join(path)}
    if rf:
        digis = hearing.digipeaters(path)
        row["digis"], row["hops"] = digis, len(digis)
        if entry.get("gated_by"):
            row["category"], row["igate"] = "rf_igate", entry["gated_by"]
        else:
            row["category"] = "digi" if digis else "direct"
            row["reply_path"] = reply_path(digis)
        return row
    if entry.get("last_rf"):
        # heard by our radio once, but not in this time: on the air (an iGate's), the path kept is the old radio one
        row["category"] = "gated"
        return row
    upper = [p.upper() for p in path]
    q = next((i for i, p in enumerate(upper) if p.startswith("QA")), None)
    if q is not None and upper[q] in _GATED_Q and q + 1 < len(path):
        row["category"], row["igate"] = "gated", path[q + 1]
        row["digis"] = hearing.digipeaters(path[:q])
        row["hops"] = len(row["digis"])
    else:
        row["category"] = "internet"
    return row


def analyze(heard: dict[str, dict[str, Any]], me: str = "", now: float | None = None,
            seconds: float | None = PERIODS[0]) -> dict[str, Any]:
    """{"rows": [...], "counts": {category: n}, "digis": [(call, stations)], "rf_only": n, "total": n}."""
    now = time.time() if now is None else now
    mine = (me or "").upper().split("-")[0]
    rows = []
    for entry in list(heard.values()):
        if mine and str(entry.get("call", "")).upper().split("-")[0] == mine:
            continue  # ourselves (any SSID)
        row = classify(entry, now, seconds)
        if row:
            rows.append(row)
    order = {c: i for i, c in enumerate(CATEGORIES)}
    rows.sort(key=lambda r: (order[r["category"]], r["hops"], r["call"]))
    counts = {c: 0 for c in CATEGORIES}
    per_digi: dict[str, int] = {}
    for r in rows:
        counts[r["category"]] += 1
        if r["category"] == "digi":
            for d in dict.fromkeys(r["digis"]):
                per_digi[d] = per_digi.get(d, 0) + 1
    return {"rows": rows, "counts": counts, "total": len(rows),
            "rf_only": counts["direct"] + counts["digi"],
            "digis": sorted(per_digi.items(), key=lambda kv: (-kv[1], kv[0]))}


def iso(ts: float | None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)) if ts else ""


def to_csv(rows: list[dict[str, Any]]) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["call", "category", "hops", "digipeaters", "igate", "reply_path", "also_internet", "last_rf",
                "last_internet", "lat", "lon", "path"])
    for r in rows:
        w.writerow([r["call"], r["category"], r["hops"], " ".join(r["digis"]), r["igate"] or "", r["reply_path"],
                    "yes" if r["also_internet"] else "", iso(r["last_rf"]), iso(r["last_is"]),
                    "" if r["lat"] is None else f"{r['lat']:.5f}", "" if r["lon"] is None else f"{r['lon']:.5f}",
                    r["path"]])
    return out.getvalue()


def json_row(r: dict[str, Any]) -> dict[str, Any]:
    """A row for the API: times as ISO 8601."""
    return {**r, "last_rf": iso(r["last_rf"]) or None, "last_is": iso(r["last_is"]) or None,
            "last_heard": iso(r["last_heard"]) or None}
