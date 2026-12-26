"""How the user keeps the imported offline maps: which are hidden, the names given to them, and their order in the
list in Settings. Kept beside the list of files (Config.map_files), which says what is imported and – when the most
detailed map is not put on top by itself – in which order the maps are drawn. The order here is for the eye only.

Stored as JSON in Config.map_list; "" (an older version's settings, or nothing chosen yet) is every map shown, under
its own name, in the order of the files. Maps go by their path, as in map_files.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

NAME_MAX = 80


@dataclass
class MapList:
    hidden: set[str] = field(default_factory=set)
    names: dict[str, str] = field(default_factory=dict)  # only the maps renamed
    order: list[str] = field(default_factory=list)  # [] until one was moved

    @classmethod
    def load(cls, text: str) -> MapList:
        """Whatever cannot be read is left out: a damaged entry never hides a map."""
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        hidden, names, order = (data.get(k) for k in ("hidden", "names", "order"))
        out = cls()
        if isinstance(hidden, list):
            out.hidden = {p for p in hidden if isinstance(p, str)}
        if isinstance(names, dict):
            out.names = {p: n for p, n in names.items() if isinstance(n, str) and n.strip()}
        if isinstance(order, list):
            out.order = list(dict.fromkeys(p for p in order if isinstance(p, str)))
        return out

    def dump(self) -> str:
        data = {"hidden": sorted(self.hidden), "names": self.names, "order": self.order}
        data = {k: v for k, v in data.items() if v}
        return json.dumps(data, ensure_ascii=False) if data else ""

    def keep(self, paths: list[str]) -> None:
        """Only these maps are imported now: nothing is remembered of the others."""
        known = set(paths)
        self.hidden &= known
        self.names = {p: n for p, n in self.names.items() if p in known}
        self.order = [p for p in self.order if p in known]

    def follow(self, paths: list[str]) -> None:
        """The maps are at `paths` now: what was kept of one whose folder got another name (iOS, with an update of
        the app: …/<another ID>/data/maps/file) goes on under its new path."""
        known = set(paths)
        now = {tail: p for p in paths if (tail := _in_maps(p))}
        new = {p: now[_in_maps(p)] for p in (*self.hidden, *self.names, *self.order)
               if p not in known and _in_maps(p) in now}
        if new:
            self.hidden = {new.get(p, p) for p in self.hidden}
            self.names = {new.get(p, p): n for p, n in self.names.items()}
            self.order = list(dict.fromkeys(new.get(p, p) for p in self.order))

    def show(self, path: str, on: bool) -> None:
        (self.hidden.discard if on else self.hidden.add)(path)

    def rename(self, path: str, name: str) -> None:
        """"" (or only spaces): its own name again."""
        name = " ".join(name.split())[:NAME_MAX].strip()
        if name:
            self.names[path] = name
        else:
            self.names.pop(path, None)

    def listed(self, paths: list[str]) -> list[str]:
        """The imported maps in the user's order; those not in it (imported since) at the end."""
        known = set(paths)
        placed = [p for p in self.order if p in known]
        there = set(placed)
        return placed + [p for p in paths if p not in there]

    def move(self, paths: list[str], old: int, new: int) -> None:
        """The map at `old` in the list to `new`."""
        self.order = moved(self.listed(paths), old, new)


def _in_maps(path: str) -> str:
    """The path inside the app's own maps folder (data/maps/set/file: "set/file"); "" for a map kept elsewhere."""
    return path.replace("\\", "/").partition("/data/maps/")[2]


def moved(items: list[str], old: int, new: int) -> list[str]:
    out = list(items)
    if 0 <= old < len(out) and 0 <= new < len(out):
        out.insert(new, out.pop(old))
    return out
