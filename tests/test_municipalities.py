"""Prefecture list and distance labels for the operator's own QTH."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app_settings import AppSettings, load_settings, save_settings
from municipalities import (
    distance_km,
    find_municipality,
    format_distance,
    match_place_text,
    municipalities_in,
    prefectures,
    sort_by_distance,
)


class MunicipalityTests(unittest.TestCase):
    def test_prefecture_choice_lists_its_municipalities(self) -> None:
        names = prefectures()
        self.assertEqual(names[0], "北海道")
        self.assertEqual(names[-1], "沖縄県")
        self.assertEqual(len(names), 47)
        tokyo = [item.name for item in municipalities_in("東京都")]
        self.assertIn("豊島区", tokyo)
        self.assertNotIn("札幌市", tokyo)
        self.assertIsNotNone(find_municipality("北海道", "札幌市中央区"))
        self.assertIsNone(find_municipality("東京都", "札幌市中央区"))
        hakone = match_place_text("神奈川県箱根町")
        assert hakone is not None
        self.assertEqual(hakone.name, "箱根町")
        unique = match_place_text("豊島区")
        assert unique is not None
        self.assertEqual(unique.label, "東京都豊島区")
        self.assertIsNone(match_place_text("府中市"))

    def test_distance_label_uses_representative_points(self) -> None:
        home = find_municipality("東京都", "千代田区")
        other = find_municipality("大阪府", "大阪市")
        assert home is not None and other is not None
        kilometers = distance_km(
            home.latitude, home.longitude, other.latitude, other.longitude
        )
        self.assertGreater(kilometers, 350)
        self.assertLess(kilometers, 600)
        self.assertEqual(format_distance(0.42), "420 m")
        self.assertEqual(format_distance(12.34), "12.3 km")
        self.assertEqual(format_distance(kilometers), f"{round(kilometers):.0f} km")

    def test_sort_by_distance_keeps_unknowns_at_the_end(self) -> None:
        rows = [("far", 20.0), ("near", 3.0), ("none", None), ("mid", 8.0)]
        nearest = sort_by_distance(rows, lambda row: row[1], nearest_first=True)
        farthest = sort_by_distance(rows, lambda row: row[1], nearest_first=False)
        self.assertEqual([row[0] for row in nearest], ["near", "mid", "far", "none"])
        self.assertEqual([row[0] for row in farthest], ["far", "mid", "near", "none"])

    def test_my_qth_roundtrip(self) -> None:
        place = find_municipality("東京都", "豊島区")
        assert place is not None
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            save_settings(
                AppSettings(
                    my_qth_pref=place.pref,
                    my_qth_city=place.name,
                    my_qth_latitude=place.latitude,
                    my_qth_longitude=place.longitude,
                ),
                path,
            )
            loaded = load_settings(path)
            self.assertEqual(loaded.my_qth_pref, "東京都")
            self.assertEqual(loaded.my_qth_city, "豊島区")
            self.assertAlmostEqual(loaded.my_qth_latitude or 0, place.latitude)
            self.assertAlmostEqual(loaded.my_qth_longitude or 0, place.longitude)
