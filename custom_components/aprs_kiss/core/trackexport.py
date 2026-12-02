"""A station's trail (or our own GPS track) as a GPX 1.1 or a KML file, for other maps and programs."""

from __future__ import annotations

import datetime as dt
from xml.sax.saxutils import escape

FORMATS = ("gpx", "kml")


def _points(track) -> list[tuple[float, float, float]]:
    """(time, lat, lon) in time order, from a station's track ([time, lat, lon, …] each)."""
    out = []
    for p in track or ():
        if isinstance(p, (list, tuple)) and len(p) >= 3:
            try:
                out.append((float(p[0]), float(p[1]), float(p[2])))
            except (TypeError, ValueError):
                continue
    return sorted(out)


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_gpx(name: str, track, creator: str = "APRS & Packet") -> str:
    pts = "\n".join(f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}"><time>{_iso(t)}</time></trkpt>'
                    for t, lat, lon in _points(track))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="{escape(creator)}" xmlns="http://www.topografix.com/GPX/1/1">
  <trk>
    <name>{escape(name)}</name>
    <trkseg>
{pts}
    </trkseg>
  </trk>
</gpx>
"""


def to_kml(name: str, track) -> str:
    pts = _points(track)
    coords = " ".join(f"{lon:.6f},{lat:.6f}" for _t, lat, lon in pts)
    span = (f"<TimeSpan><begin>{_iso(pts[0][0])}</begin><end>{_iso(pts[-1][0])}</end></TimeSpan>" if pts else "")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>{escape(name)}</name>
    <Placemark>
      <name>{escape(name)}</name>
      {span}
      <LineString><tessellate>1</tessellate><coordinates>{coords}</coordinates></LineString>
    </Placemark>
  </Document>
</kml>
"""


def export(fmt: str, name: str, track) -> bytes:
    if fmt not in FORMATS:
        raise ValueError(fmt)
    return (to_gpx(name, track) if fmt == "gpx" else to_kml(name, track)).encode("utf-8")


def file_name(name: str, fmt: str, now: float | None = None) -> str:
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name) or "track"
    stamp = dt.datetime.fromtimestamp(now or dt.datetime.now().timestamp()).strftime("%Y-%m-%d-%H%M")
    return f"{safe}-{stamp}.{fmt}"
