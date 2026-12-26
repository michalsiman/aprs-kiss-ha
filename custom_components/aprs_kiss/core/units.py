"""Units the user sees: kilometres or miles, °C or °F, hPa or inHg (inches of mercury, the US).

Everything inside the app stays metric (km, m, km/h, °C, m/s); only what is shown and typed in is
converted. The default follows the country the phone or computer is set to (miles in the US, the UK,
Liberia and Myanmar; Fahrenheit in the US and a few places that follow it); Settings can choose either.
"""

from __future__ import annotations

import datetime as dt
import re
import time
from dataclasses import dataclass

KM_PER_MI = 1.609344
FT_PER_M = 3.280839895

MILES_COUNTRIES = {"US", "GB", "LR", "MM"}
FAHRENHEIT_COUNTRIES = {"US", "LR", "BS", "BZ", "KY", "PW", "FM", "MH"}
INHG_COUNTRIES = {"US"}  # the UK and Australia: hPa (millibars), as in Europe
HPA_PER_INHG = 33.8638866667

# the choices of "how far" in the map filter, the bulletins and the weather alerts: the same steps in
# either unit, kept in whole kilometres
REACH_KM = (20, 50, 100)
REACH_MI = (10, 30, 60)


# Dates and the clock. The format as the country writes it; the week in the calendar starts as there too
# (Sunday in the US, Monday in most of Europe) – the calendar takes that from its locale (calendar_locale).
DATE_FORMATS = ("dmy", "dmy_slash", "mdy", "iso")  # 28.11.2026, 28/11/2026, 11/28/2026, 2026-11-28
MDY_COUNTRIES = {"US", "PH", "FM", "MH", "PW", "BZ"}
DMY_SLASH_COUNTRIES = {"GB", "IE", "FR", "BE", "LU", "IT", "ES", "PT", "BR", "AR", "CL", "CO", "MX", "PE", "UY",
                       "AU", "NZ", "IN", "GR", "IL", "VN", "ID", "MY", "SG", "ZA", "EG"}
ISO_COUNTRIES = {"SE", "LT", "CN", "JP", "KR", "TW", "HU", "CA", "MN", "IR"}
LANGUAGE_DATES = {"en": "mdy", "fr": "dmy_slash", "it": "dmy_slash", "es": "dmy_slash", "pt_BR": "dmy_slash",
                  "sv": "iso", "ja": "iso", "zh": "iso", "vi": "dmy_slash", "hi": "dmy_slash"}  # the country unknown: as the language mostly writes it; the rest 28.11.2026
CLOCK_12_COUNTRIES = {"US", "CA", "AU", "NZ", "IN", "PH", "PK", "BD", "EG", "SA", "MY", "CO", "IE"}
SUNDAY_COUNTRIES = {"US", "CA", "BR", "MX", "JP", "IL", "PH", "IN", "ZA", "KR", "TW", "HK", "AR", "CO", "PE", "SA"}


def system_date_format(country: str | None, language: str = "") -> str:
    c = (country or "").upper()
    if c in MDY_COUNTRIES:
        return "mdy"
    if c in DMY_SLASH_COUNTRIES:
        return "dmy_slash"
    if c in ISO_COUNTRIES:
        return "iso"
    return "dmy" if c else LANGUAGE_DATES.get(language, "dmy")


def system_clock(country: str | None, language: str = "") -> str:
    c = (country or "").upper()
    if c:
        return "12" if c in CLOCK_12_COUNTRIES else "24"
    return "12" if language == "en" else "24"


def system_distance(country: str | None) -> str:
    return "mi" if (country or "").upper() in MILES_COUNTRIES else "km"


def system_temperature(country: str | None) -> str:
    return "F" if (country or "").upper() in FAHRENHEIT_COUNTRIES else "C"


def system_pressure(country: str | None) -> str:
    return "inHg" if (country or "").upper() in INHG_COUNTRIES else "hPa"


@dataclass(frozen=True)
class Units:
    distance: str = "km"  # "km" or "mi"
    temperature: str = "C"  # "C" or "F"
    comma: bool = False  # a decimal comma (most of the app's languages)
    pressure: str = "hPa"  # "hPa" or "inHg"
    date_format: str = "dmy"  # DATE_FORMATS
    clock: str = "24"  # "24" (14:30) or "12" (2:30 PM)
    country: str = ""  # the system's, for the calendar's locale when it fits the format

    @classmethod
    def choose(cls, distance: str, temperature: str, country: str | None, comma: bool = False,
               pressure: str = "", date_format: str = "", clock: str = "", language: str = "") -> Units:
        """distance / temperature / pressure / date format / clock as saved in the settings ("" = as the system
        says)."""
        return cls(distance if distance in ("km", "mi") else system_distance(country),
                   temperature if temperature in ("C", "F") else system_temperature(country), comma,
                   pressure if pressure in ("hPa", "inHg") else system_pressure(country),
                   date_format if date_format in DATE_FORMATS else system_date_format(country, language),
                   clock if clock in ("12", "24") else system_clock(country, language), (country or "").upper())

    @property
    def miles(self) -> bool:
        return self.distance == "mi"

    @property
    def unit(self) -> str:
        """The unit of distances: "km" or "mi"."""
        return self.distance

    def _num(self, value: float, digits: int) -> str:
        text = f"{value:.{digits}f}"
        return text.replace(".", ",") if self.comma else text

    # ─── distances ─────

    def from_km(self, km: float) -> float:
        """A distance in the user's unit (km or mi)."""
        return km / KM_PER_MI if self.miles else km

    def to_km(self, value: float) -> float:
        """A distance typed in the user's unit, in km."""
        return value * KM_PER_MI if self.miles else value

    def distance_text(self, km: float) -> str:
        """"350 m", "4.25 km", "12.5 km", "120 km"; or "900 ft", "2.64 mi", "12.5 mi", "75 mi"."""
        if self.miles:
            mi = km / KM_PER_MI
            if mi < 0.2:
                return f"{round(km * 1000 * FT_PER_M, -1):.0f} ft"
            value, unit = mi, "mi"
        else:
            if km < 1:
                return f"{km * 1000:.0f} m"
            value, unit = km, "km"
        digits = 2 if value < 10 else 1 if value < 100 else 0
        return f"{self._num(value, digits)} {unit}"

    def distance_short(self, km: float) -> str:
        """A distance for a list: "350 m", "3.4 km", "12 km" (or ft / mi)."""
        if self.miles:
            mi = km / KM_PER_MI
            if mi < 0.2:
                return f"{round(km * 1000 * FT_PER_M, -1):.0f} ft"
            return f"{self._num(mi, 1)} mi" if mi < 10 else f"{mi:.0f} mi"
        if km < 1:
            return f"{km * 1000:.0f} m"
        return f"{self._num(km, 1)} km" if km < 10 else f"{km:.0f} km"

    def choice(self, km: float) -> str:
        """A distance offered in a list of choices: "5 km" as it is; in miles "3.1 mi"."""
        return self.distance_short(km) if self.miles else f"{km:g} km"

    def whole(self, km: float) -> str:
        """A whole number of the user's unit: "20 km", "12 mi"."""
        return f"{self.from_km(km):.0f} {self.unit}"

    def length(self, metres: float) -> str:
        """A short length (altitude, accuracy): "350 m" or "1150 ft"."""
        return f"{metres * FT_PER_M:.0f} ft" if self.miles else f"{metres:.0f} m"

    def speed(self, kmh: float) -> str:
        return f"{kmh / KM_PER_MI:.0f} mph" if self.miles else f"{kmh:.0f} km/h"

    def wind(self, ms: float) -> str:
        """Wind (m/s inside): mph with miles, else m/s."""
        return f"{ms * 3.6 / KM_PER_MI:.0f} mph" if self.miles else f"{self._num(ms, 1)} m/s"

    def rain(self, mm: float) -> str:
        """Rain (mm inside): inches with miles, else mm."""
        return f"{self._num(mm / 25.4, 2)} in" if self.miles else f"{self._num(mm, 1)} mm"

    # ─── temperature ─────

    def temperature_value(self, celsius: float) -> float:
        return celsius * 9 / 5 + 32 if self.temperature == "F" else celsius

    @property
    def degree(self) -> str:
        return "°F" if self.temperature == "F" else "°C"

    def temperature_text(self, celsius: float) -> str:
        return f"{self._num(self.temperature_value(celsius), 1)} {self.degree}"

    # ─── pressure (hPa inside) ─────

    def pressure_text(self, hpa: float) -> str:
        """"1013 hPa" or "29.92 inHg"."""
        if self.pressure == "inHg":
            return f"{self._num(hpa / HPA_PER_INHG, 2)} inHg"
        return f"{hpa:.0f} hPa"

    # ─── the "how far" choices ─────

    def reach_choices(self) -> tuple[tuple[int, str], ...]:
        """((km, label), …) for the map filter and the bulletins: 20 / 50 / 100 km, or 10 / 30 / 60 mi (kept as km)."""
        if self.miles:
            return tuple((round(mi * KM_PER_MI), str(mi)) for mi in REACH_MI)
        return tuple((km, str(km)) for km in REACH_KM)

    def reach_nearest(self, km: float) -> int:
        """A saved distance as the nearest of the choices (150 km from an older version, or 50 km after a change
        to miles); 0 = no limit, stays."""
        return min((c for c, _ in self.reach_choices()), key=lambda c: abs(c - km)) if km else 0

    # ─── dates and times ─────

    def date_text(self, ts: float | None, year: bool = True) -> str:
        """'28.11.2026', '28/11/2026', '11/28/2026', '2026-11-28'; without the year '28.11.', '28/11', '11/28',
        '11-28'."""
        if not ts:
            return ""
        d = dt.datetime.fromtimestamp(ts)
        if self.date_format == "iso":
            return d.strftime("%Y-%m-%d" if year else "%m-%d")
        if self.date_format == "mdy":
            return f"{d.month}/{d.day}/{d.year}" if year else f"{d.month}/{d.day}"
        if self.date_format == "dmy_slash":
            return f"{d.day:02d}/{d.month:02d}/{d.year}" if year else f"{d.day:02d}/{d.month:02d}"
        return f"{d.day}.{d.month}.{d.year}" if year else f"{d.day}.{d.month}."

    def time_text(self, ts: float | None = None, seconds: bool = False) -> str:
        """'14:30' / '14:30:05', or '2:30 PM' / '2:30:05 PM'."""
        d = dt.datetime.fromtimestamp(time.time() if ts is None else ts)
        if self.clock == "12":
            return f"{d.hour % 12 or 12}:{d.minute:02d}{f':{d.second:02d}' if seconds else ''} {'AM' if d.hour < 12 else 'PM'}"
        return d.strftime("%H:%M:%S" if seconds else "%H:%M")

    def date_time_text(self, ts: float | None, year: bool = False) -> str:
        """'28.11. 14:30' (a time that is not today), '11/28 2:30 PM'."""
        return f"{self.date_text(ts, year)} {self.time_text(ts)}" if ts else ""

    @property
    def date_hint(self) -> str:
        return {"iso": "2027-05-10", "mdy": "5/10/2027", "dmy_slash": "10/05/2027"}.get(self.date_format, "10.5.2027")

    def parse_date(self, text: str | None, end: bool = False, today: float | None = None) -> float | None:
        """A day typed in the user's format (or ISO 2027-05-10 always; the year may be left out: this one) → its
        start in local time, epoch seconds; with `end` the start of the next day. '' → None; else ValueError."""
        text = (text or "").strip()
        if not text:
            return None
        if m := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text):
            y, mo, d = (int(x) for x in m.groups())
        elif m := re.fullmatch(r"(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]?\s*(\d{2,4})?\.?", text):
            a, b = int(m[1]), int(m[2])
            mo, d = (a, b) if self.date_format == "mdy" else (b, a)
            y = int(m[3]) if m[3] else dt.date.fromtimestamp(time.time() if today is None else today).year
            if y < 100:
                y += 2000
        else:
            raise ValueError("Not a date")
        day = dt.date(y, mo, d)  # ValueError for 31.2.
        try:
            if end:
                day += dt.timedelta(days=1)
            return dt.datetime(day.year, day.month, day.day).timestamp()
        except (OverflowError, OSError):
            raise ValueError("Date out of range") from None

    def calendar_locale(self, language: str) -> tuple[str, str | None]:
        """(language, country) for the date picker: its month names in the app's language and the week starting
        as the date format's country has it (en: en_US with 11/28/2026 – Sunday – else en_GB – Monday)."""
        lang, _, region = language.partition("_")
        if lang == "en":  # the US calendar starts on Sunday, the British one on Monday
            return lang, "US" if self.date_format == "mdy" else "GB"
        if region:
            return lang, region
        if self.country and system_date_format(self.country, language) == self.date_format:
            return lang, self.country
        return lang, None

    @property
    def week_starts_sunday(self) -> bool:
        return (self.country in SUNDAY_COUNTRIES) if self.country else self.date_format == "mdy"


current = Units()  # what the app shows now (set by the app from the settings and the system)
