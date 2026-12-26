"""Unit tests for QSO end / force-end helpers."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from log_store import LogStore


class LogStoreQsoTests(unittest.TestCase):
    def test_force_end_marks_open_qso(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            qso_id = store.start_qso(frequency="145.000", mode="FM")
            store.force_end_qso(qso_id, note="[forced]")
            rows = store.search_qsos(limit=10)
            self.assertEqual(len(rows), 1)
            self.assertIsNotNone(rows[0]["ended_at"])
            self.assertIn("[forced]", rows[0]["notes"])

    def test_force_end_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            qso_id = store.start_qso()
            store.end_qso(
                qso_id,
                callsign="JA1YAA",
                frequency="",
                mode="FM",
                notes="done",
            )
            store.force_end_qso(qso_id, note="[forced]")
            rows = store.search_qsos(limit=10)
            self.assertEqual(rows[0]["notes"], "done")

    def test_delete_qsos_removes_rows_and_detaches_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            keep_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA",
                    "started_at": "2024-01-01T00:00:00+00:00",
                    "ended_at": "2024-01-01T00:01:00+00:00",
                    "frequency": "145.000",
                    "mode": "FM",
                }
            )
            delete_id = store.add_completed_qso(
                {
                    "callsign": "7L1ABC",
                    "started_at": "2024-01-02T00:00:00+00:00",
                    "ended_at": "2024-01-02T00:01:00+00:00",
                    "frequency": "433.000",
                    "mode": "FM",
                }
            )
            store.save_candidate("7L1ABC", "november lima one", qso_id=delete_id)
            deleted = store.delete_qsos([delete_id, delete_id, 0, -1])
            self.assertEqual(deleted, 1)
            rows = store.search_qsos(limit=20)
            self.assertEqual([row["id"] for row in rows], [keep_id])
            candidates = store.recent_candidates(limit=20)
            self.assertEqual(len(candidates), 1)
            self.assertEqual(candidates[0]["callsign"], "7L1ABC")
            self.assertIsNone(candidates[0]["qso_id"])

    def test_locked_qsos_are_not_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            locked_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA",
                    "started_at": "2024-01-01T00:00:00+00:00",
                    "ended_at": "2024-01-01T00:01:00+00:00",
                    "mode": "FM",
                }
            )
            free_id = store.add_completed_qso(
                {
                    "callsign": "7L1ABC",
                    "started_at": "2024-01-02T00:00:00+00:00",
                    "ended_at": "2024-01-02T00:01:00+00:00",
                    "mode": "FM",
                }
            )
            self.assertEqual(store.set_qso_locked([locked_id], True), 1)
            rows = store.search_qsos(limit=10)
            by_id = {row["id"]: row for row in rows}
            self.assertEqual(by_id[locked_id]["is_locked"], "1")
            deleted = store.delete_qsos([locked_id, free_id])
            self.assertEqual(deleted, 1)
            remaining = {row["id"] for row in store.search_qsos(limit=10)}
            self.assertEqual(remaining, {locked_id})
            self.assertEqual(store.set_qso_locked([locked_id], False), 1)
            self.assertEqual(store.delete_qsos([locked_id]), 1)
            self.assertEqual(store.search_qsos(limit=10), [])

    def test_update_qso_edits_completed_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            qso_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA",
                    "started_at": "2024-01-01T00:00:00+00:00",
                    "ended_at": "2024-01-01T00:01:00+00:00",
                    "mode": "FM",
                    "notes": "old",
                }
            )
            store.set_qso_locked([qso_id], True)
            store.update_qso(
                qso_id,
                {
                    "callsign": "7L1ABC",
                    "started_at": "2024-01-01T00:00:00+00:00",
                    "ended_at": "2024-01-01T00:05:00+00:00",
                    "mode": "SSB",
                    "qsl_sent": "Y",
                    "notes": "edited",
                    "is_dx": "1",
                },
            )
            row = store.get_qso(qso_id)
            assert row is not None
            self.assertEqual(row["callsign"], "7L1ABC")
            self.assertEqual(row["mode"], "SSB")
            self.assertEqual(row["qsl_sent"], "Y")
            self.assertEqual(row["notes"], "edited")
            self.assertEqual(row["is_dx"], "1")
            self.assertEqual(row["is_locked"], "1")

    def test_fill_empty_qth_keeps_existing_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            blank_id = store.add_completed_qso(
                {
                    "callsign": "ja1yaa",
                    "started_at": "2024-01-01T00:00:00+00:00",
                    "mode": "FM",
                    "qth": "  ",
                }
            )
            kept_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA",
                    "started_at": "2024-01-02T00:00:00+00:00",
                    "mode": "FM",
                    "qth": "横浜市",
                    "gridsquare": "PM95",
                }
            )
            other_id = store.add_completed_qso(
                {
                    "callsign": "7L1ABC",
                    "started_at": "2024-01-03T00:00:00+00:00",
                    "mode": "FM",
                }
            )
            skip_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA",
                    "started_at": "2024-01-04T00:00:00+00:00",
                    "mode": "FM",
                }
            )
            portable_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA/P",
                    "started_at": "2024-01-05T00:00:00+00:00",
                    "mode": "FM",
                }
            )
            other_portable_id = store.add_completed_qso(
                {
                    "callsign": "7L1ABC/P",
                    "started_at": "2024-01-06T00:00:00+00:00",
                    "mode": "FM",
                }
            )
            filled = store.fill_empty_qth(
                {" ja1yaa ": "東京都豊島区", "7L1ABC": "", "JL1ZZZ": "世田谷区"},
                skip_ids={skip_id},
            )
            self.assertEqual(filled, 1)
            blank = store.get_qso(blank_id)
            kept = store.get_qso(kept_id)
            other = store.get_qso(other_id)
            skipped = store.get_qso(skip_id)
            assert blank is not None and kept is not None
            assert other is not None and skipped is not None
            self.assertEqual(blank["qth"], "東京都豊島区")
            self.assertEqual(kept["qth"], "横浜市")
            self.assertEqual(kept["gridsquare"], "PM95")
            portable = store.get_qso(portable_id)
            other_portable = store.get_qso(other_portable_id)
            assert portable is not None and other_portable is not None
            listed = store.list_qsos_for_callsign("JA1YAA/1")
            self.assertEqual(
                [row["callsign"] for row in listed],
                ["JA1YAA/P", "JA1YAA", "JA1YAA", "JA1YAA"],
            )
            self.assertEqual(portable["qth"], "")
            self.assertEqual(other["qth"], "")
            self.assertEqual(other_portable["qth"], "")
            self.assertEqual(skipped["qth"], "")

    def test_set_qth_keeps_slash_callsign_separate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            base_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA",
                    "started_at": "2024-01-01T00:00:00+00:00",
                    "mode": "FM",
                    "qth": "東京都豊島区",
                }
            )
            portable_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA/P",
                    "started_at": "2024-01-02T00:00:00+00:00",
                    "mode": "FM",
                    "qth": "東京都豊島区",
                }
            )
            mobile_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA/1",
                    "started_at": "2024-01-03T00:00:00+00:00",
                    "mode": "FM",
                    "qth": "東京都豊島区",
                }
            )
            self.assertEqual(
                store.set_qth_for_exact_callsign("JA1YAA/P", "神奈川県箱根町"),
                1,
            )
            groups = store.list_qth_groups_for_callsign("JA1YAA")
            self.assertEqual(
                [(row["callsign"], row["qth"], row["count"]) for row in groups],
                [
                    ("JA1YAA", "東京都豊島区", 1),
                    ("JA1YAA/1", "東京都豊島区", 1),
                    ("JA1YAA/P", "神奈川県箱根町", 1),
                ],
            )
            base = store.get_qso(base_id)
            portable = store.get_qso(portable_id)
            mobile = store.get_qso(mobile_id)
            assert base is not None and portable is not None and mobile is not None
            self.assertEqual(base["callsign"], "JA1YAA")
            self.assertEqual(base["qth"], "東京都豊島区")
            self.assertEqual(portable["callsign"], "JA1YAA/P")
            self.assertEqual(portable["qth"], "神奈川県箱根町")
            self.assertEqual(mobile["callsign"], "JA1YAA/1")
            self.assertEqual(mobile["qth"], "東京都豊島区")

    def test_list_base_grids_uses_the_newest_exact_callsign(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            store.add_completed_qso(
                {
                    "callsign": "BG5JGG",
                    "started_at": "2024-01-01T00:00:00+00:00",
                    "mode": "FT8",
                    "gridsquare": "OL79",
                    "qth": "China",
                }
            )
            store.add_completed_qso(
                {
                    "callsign": "BG5JGG",
                    "started_at": "2024-01-02T00:00:00+00:00",
                    "mode": "FT8",
                    "gridsquare": "PM95",
                    "qth": "",
                }
            )
            store.add_completed_qso(
                {
                    "callsign": "BG5JGG/P",
                    "started_at": "2024-01-03T00:00:00+00:00",
                    "mode": "FT8",
                    "gridsquare": "QN00",
                    "qth": "Portable",
                }
            )
            self.assertEqual(store.list_base_grids(), {"BG5JGG": ("PM95", "")})
            self.assertEqual(store.list_base_places(), {"BG5JGG": "China"})

    def test_list_suffix_qths_skips_blank_and_splits_places(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            store.add_completed_qso(
                {
                    "callsign": "JA1YAA",
                    "started_at": "2024-01-01T00:00:00+00:00",
                    "mode": "FM",
                    "qth": "東京都豊島区",
                }
            )
            store.add_completed_qso(
                {
                    "callsign": "JA1YAA/P",
                    "started_at": "2024-01-02T00:00:00+00:00",
                    "mode": "FM",
                    "qth": "神奈川県箱根町",
                }
            )
            store.add_completed_qso(
                {
                    "callsign": "JA1YAA/P",
                    "started_at": "2024-01-03T00:00:00+00:00",
                    "mode": "FM",
                    "qth": "静岡県熱海市",
                }
            )
            store.add_completed_qso(
                {
                    "callsign": "JA1YAA/1",
                    "started_at": "2024-01-04T00:00:00+00:00",
                    "mode": "FM",
                }
            )
            self.assertEqual(
                store.list_suffix_qths(),
                [
                    ("JA1YAA/P", "神奈川県箱根町", 1),
                    ("JA1YAA/P", "静岡県熱海市", 1),
                ],
            )

    def test_set_qso_qth_changes_only_that_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LogStore(Path(tmp) / "logger.sqlite3")
            first_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA/P",
                    "started_at": "2024-01-01T00:00:00+00:00",
                    "mode": "FM",
                    "qth": "",
                }
            )
            second_id = store.add_completed_qso(
                {
                    "callsign": "JA1YAA/P",
                    "started_at": "2024-01-02T00:00:00+00:00",
                    "mode": "FM",
                    "qth": "静岡県熱海市",
                }
            )
            store.set_qso_qth(first_id, " 神奈川県箱根町 ")
            first = store.get_qso(first_id)
            second = store.get_qso(second_id)
            assert first is not None and second is not None
            self.assertEqual(first["callsign"], "JA1YAA/P")
            self.assertEqual(first["qth"], "神奈川県箱根町")
            self.assertEqual(second["qth"], "静岡県熱海市")


if __name__ == "__main__":
    unittest.main()
