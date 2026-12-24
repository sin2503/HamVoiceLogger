"""HamQTH English QTH text resolves to one municipality."""

from __future__ import annotations

import unittest

from english_qth import match_english_qth


class EnglishQthTests(unittest.TestCase):
    def test_hamqth_separators_and_suffixes(self) -> None:
        cases = {
            "Kumagaya-city Saitama": "埼玉県熊谷市",
            "Itabashi-ku Tokyo": "東京都板橋区",
            "Funabashi; Chiba": "千葉県船橋市",
            "Nisiyamadai Nagasaki City": "長崎県長崎市",
            "Hasuda-city; Saitama-pref.#349-0131": "埼玉県蓮田市",
            "Miyakojima-ku;osaka": "大阪府大阪市都島区",
            "Ohnahama;iwaki-city;fukushima": "福島県いわき市",
            "Atsugi-shi Kanagawa-ken": "神奈川県厚木市",
            "Higashi-nada-ku; Kobe; 658": "兵庫県神戸市東灘区",
            "Higashihiroshimacity/hiroshima": "広島県東広島市",
            "Tsuduki Yokohama": "神奈川県横浜市都筑区",
            "Wako City Saitama #351-0101": "埼玉県和光市",
            "Nishinomiya; Hyogo Japan": "兵庫県西宮市",
        }
        for text, label in cases.items():
            found = match_english_qth(text)
            self.assertIsNotNone(found, text)
            assert found is not None
            self.assertEqual(found.label, label, text)

    def test_prefecture_only_and_bureau_stay_unmatched(self) -> None:
        self.assertIsNone(match_english_qth("Tokyo"))
        self.assertIsNone(match_english_qth("Saitama-pref"))
        self.assertIsNone(match_english_qth("Via Bureau"))
        self.assertIsNone(match_english_qth("京都府"))
