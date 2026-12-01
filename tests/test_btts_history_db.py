import tempfile
import unittest
from pathlib import Path

import scripts.btts_history_db as db


class BttsHistoryDatabaseTests(unittest.TestCase):
    def test_normalise_open_matchday_row(self):
        item = db._normalise({
            "date": "2026-12-01", "home": "Home FC", "away": "Away FC",
            "ft_home": "2", "ft_away": "1", "_league": "Test League",
        }, "fixture-feed")
        self.assertIsNotNone(item)
        self.assertEqual(item[1], "2026-12-01")
        self.assertEqual(item[6:8], (2, 1))

    def test_reject_incomplete_or_unfinished_rows(self):
        self.assertIsNone(db._normalise({"date": "2026-12-01", "home": "A", "away": "B"}, "x"))
        self.assertIsNone(db._normalise({"date": "2026-12-01", "home": "A", "ft_home": 1, "ft_away": 0}, "x"))


if __name__ == "__main__":
    unittest.main()
