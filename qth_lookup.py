"""Callsign locations for the map tab.

HamQTH is preferred. Stations it cannot place fall through to the MIC
radio-station Web-API, which is asked only for a municipality. Names,
street addresses, and license numbers are never stored. Results live in
``~/.ham_voice_logger/qth_cache.sqlite3``, separate from the QSO log.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from english_qth import match_english_qth
from municipalities import distance_km, format_distance, match_place_text


# The portal returns 403 for a short application name. A browser User-Agent is accepted.
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_SOUMU_LIST = "https://www.tele.soumu.go.jp/musen/list"
_GSI_SEARCH = "https://msearch.gsi.go.jp/address-search/AddressSearch"
_NOMINATIM_SEARCH = "https://nominatim.openstreetmap.org/search"
_NOMINATIM_UA = "HAMVoiceLogger/0.6 (local amateur radio log)"
_FOUND_TTL = timedelta(days=90)
_MISS_TTL = timedelta(days=14)
_PAGE_SIZE = 100
_MAX_PAGES = 3
_JAPAN_CALL = re.compile(r"^(?:[78][J-N]|J[A-S])\d")
_CJK_CITY = re.compile(r"[\u4e00-\u9fff]{1,16}市")
_ENGLISH_CITY = re.compile(r"\b([A-Za-z][A-Za-z .'-]{0,40}?\s+City)\b", re.IGNORECASE)
_JAPAN_PLACE = re.compile(r"日本|にほん|Japan", re.IGNORECASE)
_nominatim_lock = threading.Lock()
_nominatim_last = 0.0


class QthLookupError(RuntimeError):
    """A network or response failure while resolving a station location."""


@dataclass(frozen=True)
class QthPin:
    callsign: str
    location: str
    latitude: float | None
    longitude: float | None
    source: str
    qso_count: int = 0
    pin_id: str = ""

    @property
    def found(self) -> bool:
        return bool(self.location) and self.source in {"hamqth", "soumu", "qso", "grid"}

    @property
    def identity(self) -> str:
        return self.pin_id or self.callsign


@dataclass(frozen=True)
class QthLoadResult:
    pins: list[QthPin]
    cached: int
    hamqth_calls: int
    soumu_calls: int
    missing: int
    errors: tuple[str, ...]


def maidenhead_center(grid: str) -> tuple[float, float] | None:
    """Return the center latitude and longitude of a 4, 6, or 8 character grid."""
    text = grid.strip().upper()
    if len(text) not in {4, 6, 8}:
        return None
    if not (text[:2].isalpha() and text[2:4].isdigit()):
        return None
    if len(text) >= 6 and not text[4:6].isalpha():
        return None
    if len(text) == 8 and not text[6:8].isdigit():
        return None
    longitude = (ord(text[0]) - ord("A")) * 20 - 180
    latitude = (ord(text[1]) - ord("A")) * 10 - 90
    longitude += int(text[2]) * 2
    latitude += int(text[3])
    lon_size = 2.0
    lat_size = 1.0
    if len(text) >= 6:
        longitude += (ord(text[4]) - ord("A")) * (2 / 24)
        latitude += (ord(text[5]) - ord("A")) * (1 / 24)
        lon_size = 2 / 24
        lat_size = 1 / 24
    if len(text) == 8:
        longitude += int(text[6]) * (2 / 240)
        latitude += int(text[7]) * (1 / 240)
        lon_size = 2 / 240
        lat_size = 1 / 240
    return latitude + lat_size / 2, longitude + lon_size / 2


def place_from_hamqth(record: dict[str, Any]) -> tuple[str, float | None, float | None] | None:
    """Location text and coordinates from a HamQTH record.

    A grid fixes the pin. The QTH text is only a label. Name and address
    fields are ignored.
    """
    grid = str(record.get("gridsquare") or "").strip()
    qth = str(record.get("qth") or "").strip()
    center = maidenhead_center(grid)
    if center is not None:
        return qth or grid.upper(), center[0], center[1]
    if qth:
        return qth, None, None
    return None


def _usable_place(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    if set(text) <= {"*", "＊", " ", "　"}:
        return ""
    return text


def choose_soumu_location(stations: list[dict[str, Any]], callsign: str) -> str | None:
    """Pick one municipality for an exact callsign match.

    The search is a prefix match, so other callsigns in the payload are
    dropped. A fixed station (``移動しない``) wins, and the latest license
    date breaks ties. Licensee names are not read.
    """
    wanted = _normalize_callsign(callsign)
    matches: list[tuple[bool, str, str]] = []
    for station in stations:
        detail = station.get("detailInfo") if isinstance(station, dict) else None
        if not isinstance(detail, dict):
            continue
        ident = str(detail.get("identificationSignals") or "").strip().upper()
        if ident != wanted:
            continue
        place = _usable_place(str(detail.get("radioEuipmentLocation") or ""))
        if not place:
            listing = station.get("listInfo") if isinstance(station.get("listInfo"), dict) else {}
            place = _usable_place(str(listing.get("tdfkCd") or ""))
        if not place:
            continue
        fixed = str(detail.get("movementArea") or "").strip() == "移動しない"
        licensed = str(detail.get("licenseDate") or "")
        matches.append((fixed, licensed, place))
    if not matches:
        return None
    fixed_rows = [row for row in matches if row[0]]
    pool = fixed_rows or matches
    pool.sort(key=lambda row: (row[1], row[2]))
    return pool[-1][2]


def _soumu_request(callsign: str, start: int) -> Request:
    query = urlencode(
        {
            "ST": "1",
            "OF": "2",
            "DA": "1",
            "OW": "AT",
            "DC": "1",
            "SC": str(start),
            "MA": callsign,
            "MC": "1",
        }
    )
    return Request(
        f"{_SOUMU_LIST}?{query}",
        headers={"User-Agent": _BROWSER_UA, "Accept": "application/json,text/plain,*/*"},
    )


def fetch_soumu_location(
    callsign: str,
    *,
    opener: Callable[..., Any] = urlopen,
    timeout: float = 20,
) -> str | None:
    """Return the municipality for ``callsign``, or None when it is not published."""
    normalized = _normalize_callsign(callsign)
    if not normalized:
        return None
    collected: list[dict[str, Any]] = []
    start = 1
    for _ in range(_MAX_PAGES):
        request = _soumu_request(normalized, start)
        try:
            with opener(request, timeout=timeout) as response:
                payload = response.read()
        except HTTPError as exc:
            raise QthLookupError(f"総務省の無線局検索に失敗しました (HTTP {exc.code})。") from None
        except (URLError, TimeoutError, OSError):
            raise QthLookupError("総務省の無線局検索へ接続できません。") from None
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise QthLookupError("総務省の無線局検索から不正な応答を受け取りました。") from exc
        rows = data.get("musen") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows:
            break
        collected.extend(row for row in rows if isinstance(row, dict))
        info = data.get("musenInformation") if isinstance(data, dict) else None
        total = 0
        if isinstance(info, dict):
            try:
                total = int(info.get("totalCount") or 0)
            except (TypeError, ValueError):
                total = 0
        if total and len(collected) >= total:
            break
        if len(rows) < _PAGE_SIZE:
            break
        start += len(rows)
    return choose_soumu_location(collected, normalized)


def coordinates_from_gsi_payload(payload: Any) -> tuple[float, float] | None:
    if not isinstance(payload, list) or not payload:
        return None
    feature = payload[0]
    if not isinstance(feature, dict):
        return None
    geometry = feature.get("geometry")
    if not isinstance(geometry, dict):
        return None
    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, list) or len(coordinates) < 2:
        return None
    try:
        longitude = float(coordinates[0])
        latitude = float(coordinates[1])
    except (TypeError, ValueError):
        return None
    return latitude, longitude


def geocode_gsi(
    place: str,
    *,
    opener: Callable[..., Any] = urlopen,
    timeout: float = 15,
) -> tuple[float, float] | None:
    """Geocode a Japanese municipality with the Geospatial Information Authority."""
    query = place.strip()
    if not query:
        return None
    request = Request(
        f"{_GSI_SEARCH}?q={quote(query)}",
        headers={"User-Agent": _BROWSER_UA, "Accept": "application/json"},
    )
    try:
        with opener(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return coordinates_from_gsi_payload(payload)


def _normalize_callsign(value: str) -> str:
    """Base callsign. A suffix such as ``/P`` or ``/1`` is not part of the lookup."""
    text = unicodedata.normalize("NFKC", value).strip().upper()
    base, _slash, _rest = text.partition("/")
    return base.strip()


def is_japan_callsign(callsign: str) -> bool:
    """True for a Japanese amateur prefix. ``JT`` is not Japan."""
    return _JAPAN_CALL.match(_normalize_callsign(callsign)) is not None


def _place_cache_key(place: str) -> str:
    text = unicodedata.normalize("NFKC", place or "").strip()
    if not text:
        return ""
    return "PLACE:" + text


def coordinates_for_qso_qth(
    place: str,
    *,
    cache: QthCache | None = None,
    geocode: Callable[[str], tuple[float, float] | None] | None = None,
) -> tuple[float, float] | None:
    """Place a QSO QTH. Local municipality, English QTH, and grid first."""
    query = unicodedata.normalize("NFKC", place or "").strip()
    if not query:
        return None
    municipality = match_place_text(query) or match_english_qth(query)
    if municipality is not None:
        return municipality.latitude, municipality.longitude
    grid = maidenhead_center(query)
    if grid is not None:
        return grid
    if cache is not None:
        stored = cache.get_place(query)
        if stored is not None:
            return stored
    if geocode is None:
        return None
    found = geocode(query)
    if found is None:
        return None
    if cache is not None:
        cache.put_place(query, found[0], found[1])
    return found


def overseas_geocode_queries(place: str) -> list[str]:
    """Search texts for an overseas QTH, city name before the raw line."""
    query = unicodedata.normalize("NFKC", place or "").strip()
    if not query:
        return []
    found: list[str] = []

    def add(text: str) -> None:
        cleaned = re.sub(r"\s+", " ", text).strip(" ,，、")
        if cleaned and cleaned not in found:
            found.append(cleaned)

    for city in _CJK_CITY.findall(query):
        add(city)
    for match in _ENGLISH_CITY.finditer(query):
        add(match.group(1))
    add(query)
    add(re.sub(r"[,，、;/]+", " ", query))
    return found


def _pause_nominatim() -> None:
    global _nominatim_last
    with _nominatim_lock:
        wait = 1.05 - (time.monotonic() - _nominatim_last)
        if wait > 0:
            time.sleep(wait)
        _nominatim_last = time.monotonic()


def geocode_nominatim(
    place: str,
    *,
    opener: Callable[..., Any] = urlopen,
    timeout: float = 15,
) -> tuple[float, float] | None:
    """Geocode one overseas place name. Japanese hits are dropped."""
    query = place.strip()
    if not query:
        return None
    _pause_nominatim()
    params = urlencode(
        {"format": "json", "limit": 1, "addressdetails": 1, "q": query}
    )
    request = Request(
        f"{_NOMINATIM_SEARCH}?{params}",
        headers={"User-Agent": _NOMINATIM_UA, "Accept": "application/json"},
    )
    try:
        with opener(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
        return None
    hit = payload[0]
    address = hit.get("address") if isinstance(hit.get("address"), dict) else {}
    country = str(address.get("country_code") or "").strip().lower()
    if country == "jp" and _JAPAN_PLACE.search(query) is None:
        return None
    try:
        latitude = float(hit.get("lat"))
        longitude = float(hit.get("lon"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(latitude) or not math.isfinite(longitude):
        return None
    return latitude, longitude


def geocode_overseas_qth(
    place: str,
    *,
    geocode: Callable[[str], tuple[float, float] | None] = geocode_nominatim,
) -> tuple[float, float] | None:
    """Resolve an overseas QTH without the Japanese address search."""
    for query in overseas_geocode_queries(place):
        found = geocode(query)
        if found is not None:
            return found
    return None


def coordinates_for_overseas_qth(
    place: str,
    *,
    cache: QthCache | None = None,
    geocode: Callable[[str], tuple[float, float] | None] | None = None,
) -> tuple[float, float] | None:
    """Place an overseas QTH. Japanese municipality matching is not used."""
    query = unicodedata.normalize("NFKC", place or "").strip()
    if not query:
        return None
    grid = maidenhead_center(query)
    if grid is not None:
        return grid
    if cache is not None:
        stored = cache.get_place(query)
        if stored is not None:
            return stored
    if geocode is None:
        return None
    found = geocode(query)
    if found is None:
        return None
    if cache is not None:
        cache.put_place(query, found[0], found[1])
    return found


def suffix_qth_pins(
    rows: list[tuple[str, str, int]],
    *,
    cache: QthCache | None = None,
    geocode: Callable[[str], tuple[float, float] | None] | None = None,
    overseas_geocode: Callable[[str], tuple[float, float] | None] | None = None,
) -> list[QthPin]:
    """Pins for slash-suffixed callsigns whose QTH is already known."""
    pins: list[QthPin] = []
    for raw_call, raw_place, count in rows:
        callsign = unicodedata.normalize("NFKC", raw_call or "").strip().upper()
        place = str(raw_place or "").strip()
        if not callsign or "/" not in callsign or not place:
            continue
        if is_japan_callsign(callsign):
            coords = coordinates_for_qso_qth(place, cache=cache, geocode=geocode)
        else:
            coords = coordinates_for_overseas_qth(
                place, cache=cache, geocode=overseas_geocode
            )
        latitude = coords[0] if coords is not None else None
        longitude = coords[1] if coords is not None else None
        pins.append(
            QthPin(
                callsign,
                place,
                latitude,
                longitude,
                "qso",
                int(count),
                pin_id=f"{callsign}\t{place}",
            )
        )
    return pins


def _pin_distance_km(
    pin: QthPin, home: tuple[float, float] | None
) -> float | None:
    if home is None or pin.latitude is None or pin.longitude is None:
        return None
    return distance_km(home[0], home[1], pin.latitude, pin.longitude)


def suffix_pin_repeats_base(
    base: QthPin,
    suffix: QthPin,
    home: tuple[float, float] | None = None,
) -> bool:
    """True when the portable pin is the same distance as the base callsign."""
    base_km = _pin_distance_km(base, home)
    suffix_km = _pin_distance_km(suffix, home)
    if base_km is not None and suffix_km is not None:
        return format_distance(base_km) == format_distance(suffix_km)
    if (
        base.latitude is not None
        and suffix.latitude is not None
        and base.longitude is not None
        and suffix.longitude is not None
    ):
        return (
            abs(base.latitude - suffix.latitude) < 1e-6
            and abs(base.longitude - suffix.longitude) < 1e-6
        )
    base_place = base.location.strip()
    return bool(base_place) and base_place == suffix.location.strip()


def merge_map_pins(
    base_pins: list[QthPin],
    suffix_pins: list[QthPin],
    *,
    home: tuple[float, float] | None = None,
) -> list[QthPin]:
    """Base-station pins plus portable pins, ordered by callsign.

    A ``/P`` or ``/1`` pin is omitted when its distance matches the base
    callsign. Without an operator QTH, the same place is omitted instead.
    """
    bases = {pin.callsign: pin for pin in base_pins}
    kept: list[QthPin] = []
    for pin in suffix_pins:
        base_call = pin.callsign.split("/", 1)[0]
        base = bases.get(base_call)
        if base is not None and suffix_pin_repeats_base(base, pin, home):
            continue
        kept.append(pin)
    return sorted(
        [*base_pins, *kept],
        key=lambda pin: (pin.callsign, pin.location, pin.identity),
    )


class QthCache:
    """Persistent location cache. The table has no name column."""

    def __init__(self, database_path: str | Path | None = None) -> None:
        if database_path is None:
            database_path = Path.home() / ".ham_voice_logger" / "qth_cache.sqlite3"
        self.database_path = Path(database_path).expanduser()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS qth_cache (
                       callsign TEXT PRIMARY KEY,
                       source TEXT NOT NULL,
                       location TEXT NOT NULL,
                       latitude REAL,
                       longitude REAL,
                       fetched_at TEXT NOT NULL
                   )"""
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def get(self, callsign: str, *, now: datetime | None = None) -> QthPin | None:
        normalized = _normalize_callsign(callsign)
        if not normalized:
            return None
        with self._connect() as connection:
            row = connection.execute(
                """SELECT callsign, source, location, latitude, longitude, fetched_at
                   FROM qth_cache WHERE callsign = ?""",
                (normalized,),
            ).fetchone()
        if row is None:
            return None
        pin = _pin_from_row(row)
        moment = now or datetime.now().astimezone()
        try:
            fetched = datetime.fromisoformat(str(row["fetched_at"]))
        except ValueError:
            return None
        if fetched.tzinfo is None:
            fetched = fetched.astimezone()
        ttl = _FOUND_TTL if pin.found else _MISS_TTL
        if moment - fetched > ttl:
            return None
        return pin

    def get_place(
        self, place: str, *, now: datetime | None = None
    ) -> tuple[float, float] | None:
        """Coordinates remembered for one QTH text. The key is not a callsign."""
        key = _place_cache_key(place)
        if not key:
            return None
        with self._connect() as connection:
            row = connection.execute(
                """SELECT latitude, longitude, fetched_at
                   FROM qth_cache WHERE callsign = ?""",
                (key,),
            ).fetchone()
        if row is None or row["latitude"] is None or row["longitude"] is None:
            return None
        moment = now or datetime.now().astimezone()
        try:
            fetched = datetime.fromisoformat(str(row["fetched_at"]))
        except ValueError:
            return None
        if fetched.tzinfo is None:
            fetched = fetched.astimezone()
        if moment - fetched > _FOUND_TTL:
            return None
        return float(row["latitude"]), float(row["longitude"])

    def put_place(
        self,
        place: str,
        latitude: float,
        longitude: float,
        *,
        now: datetime | None = None,
    ) -> None:
        key = _place_cache_key(place)
        if not key:
            return
        moment = (now or datetime.now().astimezone()).isoformat(timespec="seconds")
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO qth_cache
                       (callsign, source, location, latitude, longitude, fetched_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(callsign) DO UPDATE SET
                       source = excluded.source,
                       location = excluded.location,
                       latitude = excluded.latitude,
                       longitude = excluded.longitude,
                       fetched_at = excluded.fetched_at""",
                (key, "qso", place.strip(), float(latitude), float(longitude), moment),
            )

    def put(self, pin: QthPin, *, now: datetime | None = None) -> None:
        moment = (now or datetime.now().astimezone()).isoformat(timespec="seconds")
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO qth_cache
                       (callsign, source, location, latitude, longitude, fetched_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(callsign) DO UPDATE SET
                       source = excluded.source,
                       location = excluded.location,
                       latitude = excluded.latitude,
                       longitude = excluded.longitude,
                       fetched_at = excluded.fetched_at""",
                (
                    _normalize_callsign(pin.callsign),
                    pin.source,
                    pin.location,
                    pin.latitude,
                    pin.longitude,
                    moment,
                ),
            )


def _pin_from_row(row: sqlite3.Row) -> QthPin:
    latitude = row["latitude"]
    longitude = row["longitude"]
    return QthPin(
        callsign=str(row["callsign"]),
        location=str(row["location"] or ""),
        latitude=float(latitude) if latitude is not None else None,
        longitude=float(longitude) if longitude is not None else None,
        source=str(row["source"] or ""),
    )


def cached_qth_pins(
    callsigns: list[tuple[str, int]],
    cache: QthCache,
    *,
    now: datetime | None = None,
) -> tuple[list[QthPin], int]:
    """Saved locations for the current log, without contacting a network.

    The second value is how many callsigns still have no fresh cache entry.
    """
    counts: dict[str, int] = {}
    for raw, count in callsigns:
        callsign = _normalize_callsign(raw)
        if callsign:
            counts[callsign] = counts.get(callsign, 0) + int(count)
    pins: list[QthPin] = []
    pending = 0
    for callsign in sorted(counts):
        stored = cache.get(callsign, now=now)
        if stored is None:
            pending += 1
            continue
        if not stored.found:
            continue
        pins.append(
            QthPin(
                stored.callsign,
                stored.location,
                stored.latitude,
                stored.longitude,
                stored.source,
                counts[callsign],
            )
        )
    return pins, pending


def pins_with_log_grids(
    pins: list[QthPin],
    callsigns: list[tuple[str, int]],
    grids: dict[str, tuple[str, str]],
) -> list[QthPin]:
    """Place logged stations from the QSO grid when lookup left no pin."""
    counts: dict[str, int] = {}
    for raw, count in callsigns:
        callsign = _normalize_callsign(raw)
        if callsign:
            counts[callsign] = counts.get(callsign, 0) + int(count)
    placed = {pin.callsign: pin for pin in pins}
    for callsign, pin in list(placed.items()):
        if pin.latitude is not None and pin.longitude is not None:
            continue
        grid, _qth = grids.get(callsign, ("", ""))
        center = maidenhead_center(grid)
        if center is None:
            continue
        placed[callsign] = QthPin(
            pin.callsign,
            pin.location,
            center[0],
            center[1],
            pin.source,
            pin.qso_count,
            pin.pin_id,
        )
    for callsign, count in counts.items():
        if callsign in placed:
            continue
        grid, qth = grids.get(callsign, ("", ""))
        center = maidenhead_center(grid)
        if center is None:
            continue
        location = qth.strip() or grid.strip().upper()
        placed[callsign] = QthPin(
            callsign,
            location,
            center[0],
            center[1],
            "grid",
            count,
        )
    return sorted(placed.values(), key=lambda pin: pin.callsign)


def pins_with_overseas_qth(
    pins: list[QthPin],
    callsigns: list[tuple[str, int]],
    places: dict[str, str],
    cache: QthCache,
    *,
    geocode: Callable[[str], tuple[float, float] | None] | None = None,
) -> list[QthPin]:
    """Place an overseas station from its QSO QTH when HamQTH left no pin."""
    counts: dict[str, int] = {}
    for raw, count in callsigns:
        callsign = _normalize_callsign(raw)
        if callsign:
            counts[callsign] = counts.get(callsign, 0) + int(count)
    placed = {pin.callsign: pin for pin in pins}
    for callsign, count in counts.items():
        if is_japan_callsign(callsign):
            continue
        existing = placed.get(callsign)
        if (
            existing is not None
            and existing.latitude is not None
            and existing.longitude is not None
            and existing.source in {"hamqth", "soumu"}
        ):
            continue
        qth = str(places.get(callsign) or "").strip()
        if not qth:
            continue
        coords = coordinates_for_overseas_qth(qth, cache=cache, geocode=geocode)
        if coords is None:
            continue
        placed[callsign] = QthPin(
            callsign,
            qth,
            coords[0],
            coords[1],
            "qso",
            existing.qso_count if existing is not None else count,
        )
    return sorted(placed.values(), key=lambda pin: pin.callsign)


def fill_missing_pin_coordinates(
    pins: list[QthPin],
    cache: QthCache,
    *,
    now: datetime | None = None,
) -> list[QthPin]:
    """Fill coordinates for saved places that the local lists can resolve."""
    filled: list[QthPin] = []
    for pin in pins:
        if pin.location and (pin.latitude is None or pin.longitude is None):
            if is_japan_callsign(pin.callsign):
                coords = coordinates_for_qso_qth(pin.location, cache=cache)
            else:
                coords = coordinates_for_overseas_qth(pin.location, cache=cache)
            if coords is not None:
                pin = QthPin(
                    pin.callsign,
                    pin.location,
                    coords[0],
                    coords[1],
                    pin.source,
                    pin.qso_count,
                    pin.pin_id,
                )
                cache.put(pin, now=now)
        filled.append(pin)
    return filled


def load_qth_pins(
    callsigns: list[tuple[str, int]],
    cache: QthCache,
    *,
    hamqth_lookup: Callable[[str], dict[str, Any]] | None = None,
    fetch_soumu: Callable[[str], str | None] = fetch_soumu_location,
    geocode: Callable[[str], tuple[float, float] | None] = geocode_gsi,
    overseas_geocode: Callable[[str], tuple[float, float] | None] = geocode_overseas_qth,
    sleep: Callable[[float], None] = time.sleep,
    pause_seconds: float = 0.4,
    on_progress: Callable[[int, int, str], None] | None = None,
    now: datetime | None = None,
) -> QthLoadResult:
    """Resolve locations, using the cache before any network call."""
    counts: dict[str, int] = {}
    for raw, count in callsigns:
        callsign = _normalize_callsign(raw)
        if callsign:
            counts[callsign] = counts.get(callsign, 0) + int(count)
    ordered = sorted(counts)
    total = len(ordered)
    pins: list[QthPin] = []
    cached = 0
    hamqth_calls = 0
    soumu_calls = 0
    missing = 0
    errors: list[str] = []

    def pause() -> None:
        if pause_seconds > 0:
            sleep(pause_seconds)

    for index, callsign in enumerate(ordered, start=1):
        if on_progress is not None:
            on_progress(index, total, callsign)
        stored = cache.get(callsign, now=now)
        if stored is not None and (stored.latitude is not None or not stored.location):
            pins.append(
                QthPin(
                    stored.callsign,
                    stored.location,
                    stored.latitude,
                    stored.longitude,
                    stored.source,
                    counts[callsign],
                )
            )
            cached += 1
            if not stored.found:
                missing += 1
            continue

        location = ""
        latitude = None
        longitude = None
        source = ""
        if stored is not None:
            cached += 1
            location = stored.location
            latitude = stored.latitude
            longitude = stored.longitude
            source = stored.source
        else:
            place: tuple[str, float | None, float | None] | None = None
            if hamqth_lookup is not None:
                try:
                    place = place_from_hamqth(hamqth_lookup(callsign))
                    hamqth_calls += 1
                    pause()
                except Exception:
                    hamqth_calls += 1
                    place = None
                    pause()
            if place is not None:
                location, latitude, longitude = place
                source = "hamqth"
            else:
                try:
                    found = fetch_soumu(callsign)
                    soumu_calls += 1
                    pause()
                except QthLookupError:
                    soumu_calls += 1
                    errors.append(callsign)
                    pause()
                    continue
                if found:
                    location = found
                    source = "soumu"
                    latitude = None
                    longitude = None
                else:
                    source = "none"
                    location = ""

        if location and latitude is None:
            if is_japan_callsign(callsign):
                coords = coordinates_for_qso_qth(location)
                if coords is None:
                    try:
                        coords = geocode(location)
                    except Exception:
                        coords = None
                    pause()
            else:
                coords = maidenhead_center(location)
                if coords is None:
                    coords = cache.get_place(location)
                if coords is None:
                    try:
                        coords = overseas_geocode(location)
                    except Exception:
                        coords = None
                if coords is not None:
                    cache.put_place(location, coords[0], coords[1], now=now)
            if coords is not None:
                latitude, longitude = coords

        pin = QthPin(callsign, location, latitude, longitude, source or "none", counts[callsign])
        cache.put(pin, now=now)
        pins.append(pin)
        if not pin.found:
            missing += 1
    return QthLoadResult(
        pins=pins,
        cached=cached,
        hamqth_calls=hamqth_calls,
        soumu_calls=soumu_calls,
        missing=missing,
        errors=tuple(errors),
    )


_GOOGLE_MAPS_SERVICE = "ham-voice-logger.google-maps"
_GOOGLE_MAPS_ACCOUNT = "api_key"


def save_google_maps_api_key(api_key: str) -> None:
    """Store the Maps JavaScript API key in the OS credential store."""
    key = api_key.strip()
    if not key or any(character.isspace() for character in key):
        raise QthLookupError("GoogleマップのAPIキーを入力してください。")
    if any(character in key for character in "<>\"'`"):
        raise QthLookupError("APIキーに使えない文字が含まれています。")
    try:
        import keyring
    except Exception as exc:
        raise QthLookupError(f"OSの資格情報ストアを利用できません: {exc}") from exc
    try:
        keyring.set_password(_GOOGLE_MAPS_SERVICE, _GOOGLE_MAPS_ACCOUNT, key)
    except Exception as exc:
        raise QthLookupError(f"OSの資格情報ストアへ保存できません: {exc}") from exc


def load_google_maps_api_key() -> str:
    """Return the saved Maps JavaScript API key, or an empty string."""
    try:
        import keyring
    except Exception as exc:
        raise QthLookupError(f"OSの資格情報ストアを利用できません: {exc}") from exc
    try:
        value = keyring.get_password(_GOOGLE_MAPS_SERVICE, _GOOGLE_MAPS_ACCOUNT)
    except Exception as exc:
        raise QthLookupError(f"OSの資格情報ストアを利用できません: {exc}") from exc
    return str(value or "").strip()


def clear_google_maps_api_key() -> None:
    try:
        import keyring
        from keyring.errors import PasswordDeleteError
    except Exception as exc:
        raise QthLookupError(f"OSの資格情報ストアを利用できません: {exc}") from exc
    try:
        keyring.delete_password(_GOOGLE_MAPS_SERVICE, _GOOGLE_MAPS_ACCOUNT)
    except PasswordDeleteError:
        return
    except Exception as exc:
        raise QthLookupError(f"OSの資格情報ストアから削除できません: {exc}") from exc


def render_google_maps_html(pins: list[QthPin], api_key: str) -> str:
    """Maps JavaScript API page. Marker text is the callsign and place only."""
    points = [
        {
            "id": pin.identity,
            "callsign": pin.callsign,
            "location": pin.location,
            "lat": pin.latitude,
            "lng": pin.longitude,
        }
        for pin in pins
        if pin.found and pin.latitude is not None and pin.longitude is not None
    ]
    payload = json.dumps(points, ensure_ascii=False).replace("<", "\\u003c")
    key = quote(api_key.strip(), safe="")
    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<style>
html, body, #map {{ height: 100%; margin: 0; background: #e7eeea; }}
</style>
</head>
<body>
<div id="map"></div>
<script>
const pins = {payload};
let map = null;
let rangeCircle = null;
let pendingRange = null;
window.__hvlSelectedPin = "";
function showRange(lat, lng, radius, fit) {{
  if (!Number.isFinite(lat) || !Number.isFinite(lng) || !(radius >= 0)) return;
  pendingRange = {{ lat: lat, lng: lng, radius: radius, fit: fit !== false }};
  applyRange();
}}
function applyRange() {{
  if (!map || !pendingRange) return;
  const center = {{ lat: pendingRange.lat, lng: pendingRange.lng }};
  if (!rangeCircle) {{
    rangeCircle = new google.maps.Circle({{
      map: map,
      center: center,
      radius: pendingRange.radius,
      strokeColor: "#1a73e8",
      strokeOpacity: 0.95,
      strokeWeight: 2,
      fillColor: "#1a73e8",
      fillOpacity: 0.12,
      clickable: false,
    }});
  }} else {{
    rangeCircle.setCenter(center);
    rangeCircle.setRadius(pendingRange.radius);
  }}
  if (!pendingRange.fit) return;
  const circleBounds = rangeCircle.getBounds();
  if (circleBounds) map.fitBounds(circleBounds, 24);
}}
function clearRange() {{
  pendingRange = null;
  if (!rangeCircle) return;
  rangeCircle.setMap(null);
  rangeCircle = null;
}}
function initMap() {{
  map = new google.maps.Map(document.getElementById("map"), {{
    center: {{ lat: 36.2, lng: 138.0 }},
    zoom: 5,
    mapTypeControl: false,
    streetViewControl: false,
  }});
  const bounds = new google.maps.LatLngBounds();
  let count = 0;
  for (const pin of pins) {{
    const position = {{ lat: pin.lat, lng: pin.lng }};
    const marker = new google.maps.Marker({{ position, map, title: pin.callsign }});
    const info = new google.maps.InfoWindow();
    marker.addListener("click", () => {{
      const box = document.createElement("div");
      const title = document.createElement("b");
      title.textContent = pin.callsign;
      box.appendChild(title);
      box.appendChild(document.createElement("br"));
      box.appendChild(document.createTextNode(pin.location));
      info.setContent(box);
      info.open({{ map, anchor: marker }});
      window.__hvlSelectedPin = String(pin.id || pin.callsign);
    }});
    bounds.extend(position);
    count += 1;
  }}
  if (count === 1) {{
    map.setCenter(bounds.getCenter());
    map.setZoom(11);
  }} else if (count > 1) {{
    map.fitBounds(bounds);
  }}
  applyRange();
}}
</script>
<script async src="https://maps.googleapis.com/maps/api/js?key={key}&callback=initMap"></script>
</body>
</html>
"""


def _finite(value: float) -> bool:
    return math.isfinite(value)


def range_circle_script(
    latitude: float,
    longitude: float,
    radius_meters: float,
    *,
    fit: bool = True,
) -> str:
    """JavaScript that draws one circle once the in-app map is ready.

    The page is not reloaded. Only numbers are inserted.
    """
    lat = float(latitude)
    lng = float(longitude)
    radius = float(radius_meters)
    if not (_finite(lat) and _finite(lng) and _finite(radius)) or radius < 0:
        return clear_range_script()
    fit_js = "true" if fit else "false"
    return (
        "(function attempt(left){"
        "if(typeof showRange==='function'){"
        f"showRange({lat:.6f},{lng:.6f},{radius:.1f},{fit_js});return;"
        "}"
        "if(left>0)setTimeout(function(){attempt(left-1);},200);"
        "})(40);"
    )


def clear_range_script() -> str:
    """JavaScript that removes the range circle without reloading the map."""
    return (
        "(function attempt(left){"
        "if(typeof clearRange==='function'){clearRange();return;}"
        "if(left>0)setTimeout(function(){attempt(left-1);},200);"
        "})(40);"
    )


def google_maps_url(pin: QthPin) -> str:
    if pin.latitude is not None and pin.longitude is not None:
        query = f"{pin.latitude:.5f},{pin.longitude:.5f}"
    else:
        query = pin.location
    return "https://www.google.com/maps/search/?api=1&query=" + quote(query)


def render_qth_map_html(pins: list[QthPin]) -> str:
    """A local page of pins. Each point opens that place in Google Maps."""
    located = [pin for pin in pins if pin.found]
    plotted = [
        pin
        for pin in located
        if pin.latitude is not None and pin.longitude is not None
    ]
    width, height, pad = 880, 520, 36
    svg = ""
    if plotted:
        lats = [pin.latitude for pin in plotted if pin.latitude is not None]
        lons = [pin.longitude for pin in plotted if pin.longitude is not None]
        min_lat, max_lat = min(lats), max(lats)
        min_lon, max_lon = min(lons), max(lons)
        lat_span = max(max_lat - min_lat, 0.4)
        lon_span = max(max_lon - min_lon, 0.4)
        mid_lat = (min_lat + max_lat) / 2
        mid_lon = (min_lon + max_lon) / 2
        min_lat, max_lat = mid_lat - lat_span / 2, mid_lat + lat_span / 2
        min_lon, max_lon = mid_lon - lon_span / 2, mid_lon + lon_span / 2
        marks: list[str] = []
        for pin in plotted:
            assert pin.latitude is not None and pin.longitude is not None
            x = pad + (pin.longitude - min_lon) / lon_span * (width - pad * 2)
            y = pad + (max_lat - pin.latitude) / lat_span * (height - pad * 2)
            label = escape(pin.callsign)
            place = escape(pin.location)
            href = escape(google_maps_url(pin), quote=True)
            marks.append(
                f'<a href="{href}" target="_blank" rel="noopener">'
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="#c0392b">'
                f"<title>{label} {place}</title></circle>"
                f'<text x="{x + 8:.1f}" y="{y + 4:.1f}" font-size="12" fill="#20332d">{label}</text>'
                "</a>"
            )
        svg = (
            f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="QSOの所在地">'
            + "".join(marks)
            + "</svg>"
        )
    items = []
    for pin in located:
        source = {
            "hamqth": "HamQTH",
            "qso": "交信QTH",
            "grid": "交信グリッド",
        }.get(pin.source, "総務省")
        items.append(
            "<li><a href=\"{href}\" target=\"_blank\" rel=\"noopener\">{call}</a>"
            " — {place}（{source}、{count}件）</li>".format(
                href=escape(google_maps_url(pin), quote=True),
                call=escape(pin.callsign),
                place=escape(pin.location),
                source=source,
                count=pin.qso_count,
            )
        )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="ja">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        "<title>QSOの所在地</title>\n"
        "<style>\n"
        "body { font-family: sans-serif; color: #20332d; margin: 24px; }\n"
        "p { color: #4d635b; }\n"
        "a { color: #1d6a4f; }\n"
        "svg { background: #f4f7f5; border-radius: 12px; }\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        "<h1>QSOの所在地</h1>\n"
        "<p>点または局名を開くと、その地点を Google マップで表示します。氏名は載せていません。</p>\n"
        f"{svg}\n<ul>\n"
        + "\n".join(items)
        + "\n</ul>\n</body>\n</html>\n"
    )


def write_qth_map(pins: list[QthPin], path: str | Path | None = None) -> Path:
    if path is None:
        path = Path.home() / ".ham_voice_logger" / "qth_map.html"
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_qth_map_html(pins), encoding="utf-8")
    return target
