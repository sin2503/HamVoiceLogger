"""Location lookup keeps names out of the cache and skips repeat network calls."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from log_store import LogStore
import keyring
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from qth_lookup import (
    QthCache,
    QthLookupError,
    QthPin,
    choose_soumu_location,
    clear_google_maps_api_key,
    google_maps_url,
    load_google_maps_api_key,
    cached_qth_pins,
    fill_missing_pin_coordinates,
    is_japan_callsign,
    load_qth_pins,
    maidenhead_center,
    merge_map_pins,
    overseas_geocode_queries,
    pins_with_log_grids,
    pins_with_overseas_qth,
    place_from_hamqth,
    suffix_qth_pins,
    clear_range_script,
    range_circle_script,
    render_google_maps_html,
    render_qth_map_html,
    save_google_maps_api_key,
)


class MaidenheadTests(unittest.TestCase):
    def test_four_character_grid_uses_the_square_center(self) -> None:
        latitude, longitude = maidenhead_center("PM95") or (None, None)
        self.assertAlmostEqual(latitude or 0, 35.5)
        self.assertAlmostEqual(longitude or 0, 139.0)

    def test_hamqth_grid_is_a_place_and_the_name_is_ignored(self) -> None:
        place = place_from_hamqth(
            {
                "operator_name": "SECRET NAME",
                "qth": "世田谷区",
                "gridsquare": "PM95",
                "address": "non-public street",
            }
        )
        self.assertEqual(place, ("世田谷区", 35.5, 139.0))


class SoumuChoiceTests(unittest.TestCase):
    def test_exact_callsign_prefers_the_latest_fixed_station(self) -> None:
        stations = [
            {
                "detailInfo": {
                    "identificationSignals": "JA1RLQ",
                    "name": "他の局",
                    "radioEuipmentLocation": "茨城県潮来市",
                    "movementArea": "移動しない",
                    "licenseDate": "2024-01-01",
                    "address": "公開しない番地",
                }
            },
            {
                "detailInfo": {
                    "identificationSignals": "JA1RL",
                    "name": "一般社団法人日本アマチュア無線連盟",
                    "radioEuipmentLocation": "東京都豊島区",
                    "movementArea": "移動しない",
                    "licenseDate": "2023-04-18",
                    "address": "＊＊＊＊＊",
                }
            },
            {
                "detailInfo": {
                    "identificationSignals": "JA1RL",
                    "name": "一般社団法人日本アマチュア無線連盟",
                    "radioEuipmentLocation": "茨城県古河市",
                    "movementArea": "陸上、海上及び上空",
                    "licenseDate": "2026-10-29",
                    "address": "＊＊＊＊＊",
                }
            },
            {
                "detailInfo": {
                    "identificationSignals": "JA1RL",
                    "name": "一般社団法人日本アマチュア無線連盟",
                    "radioEuipmentLocation": "東京都世田谷区",
                    "movementArea": "移動しない",
                    "licenseDate": "2026-10-06",
                    "address": "＊＊＊＊＊",
                }
            },
        ]
        self.assertEqual(choose_soumu_location(stations, "JA1RL"), "東京都世田谷区")

    def test_street_address_is_not_a_location(self) -> None:
        stations = [
            {
                "detailInfo": {
                    "identificationSignals": "JA1AAA",
                    "name": "氏名",
                    "radioEuipmentLocation": "",
                    "address": "東京都豊島区巣鴨1-2-3",
                    "movementArea": "移動しない",
                    "licenseDate": "2024-01-01",
                },
                "listInfo": {"name": "氏名（JA1AAA）", "tdfkCd": ""},
            }
        ]
        self.assertIsNone(choose_soumu_location(stations, "JA1AAA"))


class CacheTests(unittest.TestCase):
    def test_second_load_does_not_call_hamqth_or_soumu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = QthCache(Path(tmp) / "qth_cache.sqlite3")
            with cache._connect() as connection:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(qth_cache)")}
            self.assertNotIn("name", columns)
            calls = {"hamqth": 0, "soumu": 0}

            def hamqth(callsign: str) -> dict[str, str]:
                calls["hamqth"] += 1
                return {
                    "operator_name": "SECRET NAME",
                    "qth": "世田谷区",
                    "gridsquare": "PM95",
                }

            def soumu(callsign: str) -> str | None:
                calls["soumu"] += 1
                return "東京都世田谷区"

            first = load_qth_pins(
                [("ja1abc", 2)],
                cache,
                hamqth_lookup=hamqth,
                fetch_soumu=soumu,
                geocode=lambda place: (_ for _ in ()).throw(AssertionError(place)),
                pause_seconds=0,
            )
            second = load_qth_pins(
                [("JA1ABC", 2)],
                cache,
                hamqth_lookup=hamqth,
                fetch_soumu=soumu,
                pause_seconds=0,
            )
            self.assertEqual(calls, {"hamqth": 1, "soumu": 0})
            self.assertEqual(second.cached, 1)
            self.assertEqual(second.hamqth_calls, 0)
            self.assertEqual(second.soumu_calls, 0)
            self.assertEqual(first.pins[0].location, "世田谷区")
            blob = (Path(tmp) / "qth_cache.sqlite3").read_bytes()
            self.assertNotIn("SECRET".encode(), blob)

    def test_hamqth_without_a_place_uses_soumu_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = QthCache(Path(tmp) / "qth_cache.sqlite3")
            calls = {"soumu": 0}

            def soumu(callsign: str) -> str | None:
                calls["soumu"] += 1
                if callsign == "JA1ABC":
                    return "東京都世田谷区"
                return None

            result = load_qth_pins(
                [("JA1ABC", 1), ("JH1NONE", 1)],
                cache,
                hamqth_lookup=lambda callsign: {"operator_name": "SECRET", "qth": ""},
                fetch_soumu=soumu,
                geocode=lambda place: (35.6, 139.6),
                pause_seconds=0,
            )
            again = load_qth_pins(
                [("JA1ABC", 1), ("JH1NONE", 1)],
                cache,
                hamqth_lookup=lambda callsign: (_ for _ in ()).throw(AssertionError(callsign)),
                fetch_soumu=lambda callsign: (_ for _ in ()).throw(AssertionError(callsign)),
                pause_seconds=0,
            )
            self.assertEqual(calls["soumu"], 2)
            self.assertEqual(again.soumu_calls, 0)
            self.assertEqual(again.missing, 1)
            located = [pin.location for pin in result.pins if pin.found]
            self.assertEqual(located, ["東京都世田谷区"])
            blob = (Path(tmp) / "qth_cache.sqlite3").read_bytes()
            self.assertNotIn("SECRET".encode(), blob)

    def test_soumu_error_is_not_cached(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = QthCache(Path(tmp) / "qth_cache.sqlite3")
            calls = {"soumu": 0}

            def soumu(callsign: str) -> str | None:
                calls["soumu"] += 1
                if calls["soumu"] == 1:
                    raise QthLookupError("down")
                return "東京都豊島区"

            load_qth_pins(
                [("JA1AAA", 1)],
                cache,
                fetch_soumu=soumu,
                pause_seconds=0,
            )
            second = load_qth_pins(
                [("JA1AAA", 1)],
                cache,
                fetch_soumu=soumu,
                geocode=lambda place: (35.7, 139.7),
                pause_seconds=0,
            )
            self.assertEqual(calls["soumu"], 2)
            self.assertEqual(second.pins[0].location, "東京都豊島区")

    def test_slash_suffix_is_looked_up_as_the_base_callsign(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = QthCache(Path(tmp) / "qth_cache.sqlite3")
            seen: list[str] = []

            def soumu(callsign: str) -> str | None:
                seen.append(callsign)
                if callsign == "JA1ABC":
                    return "東京都豊島区"
                return None

            result = load_qth_pins(
                [("JA1ABC/P", 1), ("ja1abc/1", 2), ("JH1XYZ/M", 1)],
                cache,
                fetch_soumu=soumu,
                geocode=lambda place: (35.7, 139.7),
                pause_seconds=0,
            )
            self.assertEqual(seen, ["JA1ABC", "JH1XYZ"])
            by_call = {pin.callsign: pin for pin in result.pins}
            self.assertEqual(by_call["JA1ABC"].qso_count, 3)
            self.assertEqual(by_call["JA1ABC"].location, "東京都豊島区")
            again = load_qth_pins(
                [("JA1ABC/P", 1)],
                cache,
                fetch_soumu=lambda callsign: (_ for _ in ()).throw(AssertionError(callsign)),
                pause_seconds=0,
            )
            self.assertEqual(again.soumu_calls, 0)
            self.assertEqual(again.pins[0].callsign, "JA1ABC")

    def test_suffix_qth_becomes_its_own_pin(self) -> None:
        pins = suffix_qth_pins(
            [
                ("JA1ABC/P", "神奈川県箱根町", 2),
                ("JA1ABC/1", "PM95", 1),
                ("JA1ABC/P", "", 1),
            ]
        )
        by_id = {pin.identity: pin for pin in pins}
        portable = by_id["JA1ABC/P\t神奈川県箱根町"]
        mobile = by_id["JA1ABC/1\tPM95"]
        self.assertEqual(len(pins), 2)
        self.assertEqual(portable.callsign, "JA1ABC/P")
        self.assertEqual(portable.location, "神奈川県箱根町")
        self.assertEqual(portable.source, "qso")
        self.assertEqual(portable.qso_count, 2)
        self.assertTrue(portable.found)
        self.assertIsNotNone(portable.latitude)
        self.assertIsNotNone(mobile.latitude)
        merged = merge_map_pins(
            [QthPin("JA1ABC", "東京都豊島区", 35.7, 139.7, "soumu", 4)],
            pins,
        )
        self.assertEqual(
            [pin.callsign for pin in merged],
            ["JA1ABC", "JA1ABC/1", "JA1ABC/P"],
        )
        home = (35.68, 139.76)
        same = suffix_qth_pins([("JA1ABC/P", "東京都豊島区", 1)])
        hidden = merge_map_pins(
            [QthPin("JA1ABC", "東京都豊島区", 35.726121, 139.716678, "soumu", 1)],
            same,
            home=home,
        )
        self.assertEqual([pin.callsign for pin in hidden], ["JA1ABC"])
        farther = merge_map_pins(
            [QthPin("JA1ABC", "東京都豊島区", 35.726121, 139.716678, "soumu", 1)],
            pins,
            home=home,
        )
        self.assertEqual(
            [pin.callsign for pin in farther],
            ["JA1ABC", "JA1ABC/1", "JA1ABC/P"],
        )

    def test_cached_pins_skip_callsigns_that_were_never_fetched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = QthCache(Path(tmp) / "qth_cache.sqlite3")
            cache.put(QthPin("JA1ABC", "東京都世田谷区", 35.6, 139.6, "soumu"))
            cache.put(QthPin("JH1NONE", "", None, None, "none"))
            pins, pending = cached_qth_pins(
                [("JA1ABC", 2), ("JH1NONE", 1), ("JA1NEW", 4)],
                cache,
            )
            self.assertEqual([pin.callsign for pin in pins], ["JA1ABC"])
            self.assertEqual(pins[0].qso_count, 2)
            self.assertEqual(pending, 1)

    def test_log_grid_places_a_station_hamqth_cannot_find(self) -> None:
        pins = pins_with_log_grids(
            [],
            [("BG5JGG", 1), ("JA1ABC/P", 1)],
            {"BG5JGG": ("OL79", "China")},
        )
        self.assertEqual([pin.callsign for pin in pins], ["BG5JGG"])
        pin = pins[0]
        self.assertEqual(pin.location, "China")
        self.assertEqual(pin.source, "grid")
        self.assertTrue(pin.found)
        self.assertAlmostEqual(pin.latitude or 0, 29.5)
        self.assertAlmostEqual(pin.longitude or 0, 115.0)
        kept = pins_with_log_grids(
            [QthPin("BG2EFX", "Daqing", 46.5625, 124.875, "hamqth", 1)],
            [("BG2EFX", 1)],
            {"BG2EFX": ("PN26", "Daqing")},
        )
        self.assertEqual(kept[0].source, "hamqth")
        self.assertEqual(kept[0].latitude, 46.5625)

    def test_japan_callsign_prefixes(self) -> None:
        self.assertTrue(is_japan_callsign("JA1ABC"))
        self.assertTrue(is_japan_callsign("jd1abc/p"))
        self.assertTrue(is_japan_callsign("7K1ABC"))
        self.assertTrue(is_japan_callsign("8J1RL"))
        self.assertFalse(is_japan_callsign("BG5JGG"))
        self.assertFalse(is_japan_callsign("HL3EFM"))
        self.assertFalse(is_japan_callsign("JT1ABC"))
        self.assertFalse(is_japan_callsign("UA0L"))

    def test_overseas_query_prefers_the_city_name(self) -> None:
        queries = overseas_geocode_queries(
            "豊満区, 中華人民共和国 吉林省 吉林市"
        )
        self.assertEqual(queries[0], "吉林市")
        self.assertIn("Jilin City", overseas_geocode_queries("Jilin City, China"))

    def test_overseas_qth_places_a_station_hamqth_cannot_find(self) -> None:
        seen: list[str] = []

        def geocode(place: str) -> tuple[float, float] | None:
            seen.append(place)
            if place == "豊満区, 中華人民共和国 吉林省 吉林市":
                return 43.835, 126.544
            return None

        with tempfile.TemporaryDirectory() as tmp:
            cache = QthCache(Path(tmp) / "qth.sqlite3")
            pins = pins_with_overseas_qth(
                [],
                [("BG5JGG", 1), ("JA1ABC", 1)],
                {
                    "BG5JGG": "豊満区, 中華人民共和国 吉林省 吉林市",
                    "JA1ABC": "東京都豊島区",
                },
                cache,
                geocode=geocode,
            )
            self.assertEqual([pin.callsign for pin in pins], ["BG5JGG"])
            pin = pins[0]
            self.assertEqual(pin.source, "qso")
            self.assertEqual(pin.location, "豊満区, 中華人民共和国 吉林省 吉林市")
            self.assertAlmostEqual(pin.latitude or 0, 43.835)
            self.assertAlmostEqual(pin.longitude or 0, 126.544)
            self.assertEqual(seen, ["豊満区, 中華人民共和国 吉林省 吉林市"])
            again = pins_with_overseas_qth(
                [],
                [("BG5JGG", 1)],
                {"BG5JGG": "豊満区, 中華人民共和国 吉林省 吉林市"},
                cache,
            )
            self.assertAlmostEqual(again[0].latitude or 0, 43.835)
            kept = pins_with_overseas_qth(
                [QthPin("BG2EFX", "Daqing", 46.5625, 124.875, "hamqth", 1)],
                [("BG2EFX", 1)],
                {"BG2EFX": "somewhere else"},
                cache,
                geocode=geocode,
            )
            self.assertEqual(kept[0].source, "hamqth")
            self.assertEqual(kept[0].latitude, 46.5625)
            self.assertEqual(seen, ["豊満区, 中華人民共和国 吉林省 吉林市"])

    def test_expired_miss_is_looked_up_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = QthCache(Path(tmp) / "qth_cache.sqlite3")
            then = datetime.now().astimezone() - timedelta(days=20)
            cache.put(
                QthPin("JA1OLD", "", None, None, "none"),
                now=then,
            )
            calls = {"soumu": 0}

            def soumu(callsign: str) -> str | None:
                calls["soumu"] += 1
                return "千葉県船橋市"

            load_qth_pins(
                [("JA1OLD", 1)],
                cache,
                fetch_soumu=soumu,
                geocode=lambda place: (35.7, 140.0),
                pause_seconds=0,
            )
            self.assertEqual(calls["soumu"], 1)

    def test_hamqth_english_qth_without_a_grid_gets_local_coordinates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = QthCache(Path(tmp) / "qth_cache.sqlite3")
            result = load_qth_pins(
                [("JE1HXZ", 1)],
                cache,
                hamqth_lookup=lambda callsign: {
                    "qth": "Kumagaya-city Saitama",
                    "gridsquare": "",
                },
                fetch_soumu=lambda callsign: (_ for _ in ()).throw(AssertionError(callsign)),
                geocode=lambda place: (_ for _ in ()).throw(AssertionError(place)),
                pause_seconds=0,
            )
            pin = result.pins[0]
            self.assertEqual(pin.location, "Kumagaya-city Saitama")
            self.assertIsNotNone(pin.latitude)
            self.assertIsNotNone(pin.longitude)
            stored = cache.get("JE1HXZ")
            assert stored is not None
            self.assertEqual(stored.latitude, pin.latitude)

    def test_saved_english_qth_gets_coordinates_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = QthCache(Path(tmp) / "qth_cache.sqlite3")
            cache.put(QthPin("JE1JAC", "Itabashi-ku Tokyo", None, None, "hamqth", 1))
            pins, pending = cached_qth_pins([("JE1JAC", 1)], cache)
            self.assertEqual(pending, 0)
            self.assertIsNone(pins[0].latitude)
            filled = fill_missing_pin_coordinates(pins, cache)
            self.assertIsNotNone(filled[0].latitude)
            stored = cache.get("JE1JAC")
            assert stored is not None
            self.assertEqual(stored.location, "Itabashi-ku Tokyo")
            self.assertEqual(stored.latitude, filled[0].latitude)


class _MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self) -> None:
        super().__init__()
        self.data: dict[tuple[str, str], str] = {}

    @property
    def name(self) -> str:
        return "memory"

    def get_password(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.data[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.data:
            raise PasswordDeleteError("missing")
        del self.data[(service, username)]


class GoogleMapsKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.previous = keyring.get_keyring()
        keyring.set_keyring(_MemoryKeyring())

    def tearDown(self) -> None:
        keyring.set_keyring(self.previous)

    def test_key_roundtrip_does_not_use_the_log_database(self) -> None:
        save_google_maps_api_key("AIzaTestKey123456")
        self.assertEqual(load_google_maps_api_key(), "AIzaTestKey123456")
        clear_google_maps_api_key()
        self.assertEqual(load_google_maps_api_key(), "")

    def test_blank_key_is_rejected(self) -> None:
        with self.assertRaises(QthLookupError):
            save_google_maps_api_key("   ")


class MapPageTests(unittest.TestCase):
    def test_page_links_to_google_maps_without_a_name(self) -> None:
        pin = QthPin("JA1ABC", "東京都世田谷区", 35.6, 139.6, "soumu", 3)
        html = render_qth_map_html([pin])
        self.assertIn(google_maps_url(pin).replace("&", "&amp;"), html)
        self.assertIn("JA1ABC", html)
        self.assertNotIn("SECRET NAME", html)
        self.assertIn("東京都世田谷区", html)

    def test_in_app_map_uses_the_key_and_drops_markup(self) -> None:
        pin = QthPin("JA1ABC", "東京都<世田谷区>", 35.6, 139.6, "soumu", 1)
        html = render_google_maps_html([pin], "AIzaTestKey123")
        self.assertIn("maps.googleapis.com/maps/api/js?key=AIzaTestKey123", html)
        self.assertIn("JA1ABC", html)
        self.assertIn("function showRange", html)
        self.assertIn("window.__hvlSelectedPin = String(pin.id || pin.callsign)", html)
        self.assertNotIn("<世田谷区>", html)
        self.assertNotIn("SECRET", html)

    def test_range_circle_script_contains_only_numbers(self) -> None:
        script = range_circle_script(35.726, 139.716, 12345.6)
        self.assertIn("showRange(35.726000,139.716000,12345.6,true)", script)
        kept = range_circle_script(35.726, 139.716, 12345.6, fit=False)
        self.assertIn("showRange(35.726000,139.716000,12345.6,false)", kept)
        self.assertNotIn("JA1", script)
        self.assertIn("clearRange", clear_range_script())


class LogCallsignTests(unittest.TestCase):
    def test_list_callsigns_counts_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            first = store.start_qso()
            store.end_qso(first, "JA1ABC", "145.000", "FM", "")
            second = store.start_qso()
            store.end_qso(second, "JA1ABC", "433.000", "FM", "")
            third = store.start_qso()
            store.end_qso(third, "JH1XYZ", "145.000", "FM", "")
            self.assertEqual(store.list_callsigns(), [("JA1ABC", 2), ("JH1XYZ", 1)])


if __name__ == "__main__":
    unittest.main()
