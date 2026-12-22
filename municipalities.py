"""Japanese prefectures and municipalities for the operator's own QTH.

Names and representative coordinates come from the bundled
``data/municipalities.csv`` (local government list). A designated city's
wards are listed as ``札幌市中央区`` in addition to the city itself.
"""

from __future__ import annotations

import csv
import math
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TypeVar


_DATA_PATH = Path(__file__).resolve().parent / "data" / "municipalities.csv"


@dataclass(frozen=True)
class Municipality:
    pref: str
    name: str
    latitude: float
    longitude: float

    @property
    def label(self) -> str:
        return f"{self.pref}{self.name}"


@lru_cache(maxsize=1)
def _catalog() -> tuple[Municipality, ...]:
    path = _DATA_PATH
    if not path.is_file():
        return ()
    rows: list[Municipality] = []
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            pref = str(row.get("pref") or "").strip()
            name = str(row.get("name") or "").strip()
            try:
                latitude = float(row.get("latitude") or "")
                longitude = float(row.get("longitude") or "")
            except ValueError:
                continue
            if pref and name:
                rows.append(Municipality(pref, name, latitude, longitude))
    return tuple(rows)


def prefectures() -> list[str]:
    """Prefecture names in the bundled list order."""
    seen: list[str] = []
    for row in _catalog():
        if row.pref not in seen:
            seen.append(row.pref)
    return seen


def municipalities_in(pref: str) -> list[Municipality]:
    """Municipalities of one prefecture, in list order."""
    wanted = pref.strip()
    if not wanted:
        return []
    return [row for row in _catalog() if row.pref == wanted]


def find_municipality(pref: str, name: str) -> Municipality | None:
    """Exact match of a prefecture and municipality name."""
    wanted_pref = pref.strip()
    wanted_name = name.strip()
    if not wanted_pref or not wanted_name:
        return None
    for row in _catalog():
        if row.pref == wanted_pref and row.name == wanted_name:
            return row
    return None


def match_place_text(text: str) -> Municipality | None:
    """Match a QTH string to one municipality when the place is unambiguous."""
    query = unicodedata.normalize("NFKC", text or "").strip()
    if not query:
        return None
    for row in _catalog():
        if row.label == query:
            return row
    for pref in prefectures():
        if query.startswith(pref):
            found = find_municipality(pref, query[len(pref) :].strip())
            if found is not None:
                return found
    hits = [row for row in _catalog() if row.name == query]
    if len(hits) == 1:
        return hits[0]
    return None


def distance_km(
    latitude: float,
    longitude: float,
    other_latitude: float,
    other_longitude: float,
) -> float:
    """Great-circle distance in kilometres."""
    radius = 6371.0
    phi1 = math.radians(latitude)
    phi2 = math.radians(other_latitude)
    d_phi = math.radians(other_latitude - latitude)
    d_lambda = math.radians(other_longitude - longitude)
    haversine = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    return 2 * radius * math.asin(min(1.0, math.sqrt(haversine)))


_T = TypeVar("_T")


def sort_by_distance(
    rows: Sequence[_T],
    kilometers_of: Callable[[_T], float | None],
    *,
    nearest_first: bool,
) -> list[_T]:
    """Order rows by distance. Rows without a distance stay at the end."""

    def key(row: _T) -> tuple[int, float]:
        kilometers = kilometers_of(row)
        if kilometers is None:
            return (1, 0.0)
        return (0, kilometers if nearest_first else -kilometers)

    return sorted(rows, key=key)


def format_distance(kilometers: float) -> str:
    """Short distance label for the map list."""
    km = max(0.0, float(kilometers))
    if km < 1:
        return f"{int(round(km * 1000))} m"
    if km < 100:
        return f"{km:.1f} km"
    return f"{round(km):.0f} km"
