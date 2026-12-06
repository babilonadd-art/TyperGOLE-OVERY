import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from scripts.publish_mobile_feed import build_feed


class MobileFeedTests(unittest.TestCase):
    def test_published_btss_fixtures_are_exposed_as_solo_items(self):
        state = {"picks": [
            {
                "market": "BTTS_FT", "delivery_status": "sent",
                "telegram_double_message_id": 101, "telegram_double_number": 1,
                "date": "2026-12-04", "kickoff_time": "2026-12-04T18:00:00+01:00",
                "home": "Home A", "away": "Away A", "league": "League A", "odds": 1.5,
                "pick_number": 1, "mobile_solo_publishable": True, "btts_double_leg_ready": True,
                "btts_double_leg_won": True, "btts_double_leg_score": "2:1",
            },
            {
                "market": "BTTS_FT", "delivery_status": "sent",
                "telegram_double_message_id": 101, "telegram_double_number": 1,
                "date": "2026-12-04", "kickoff_time": "2026-12-04T20:00:00+01:00",
                "home": "Home B", "away": "Away B", "league": "League B", "odds": 2.0,
                "pick_number": 2, "mobile_solo_publishable": True,
            },
            {
                "market": "BTTS_FT", "delivery_status": "sent",
                "home": "Unpublished", "away": "Fixture", "odds": 1.8,
                "pick_number": 3, "telegram_double_message_id": 202,
            },
            {
                "market": "OTHER", "delivery_status": "sent",
                "home": "Wrong market", "away": "Fixture",
            },
        ]}
        now = datetime(2026, 12, 4, 12, 0, tzinfo=ZoneInfo("Europe/Warsaw"))
        feed = build_feed(state, now)
        self.assertEqual(len(feed["singles"]), 2)
        self.assertEqual(feed["singles"][0]["home"], "Home B")
        settled = next(p for p in feed["singles"] if p["home"] == "Home A")
        self.assertTrue(settled["settled"])
        self.assertTrue(settled["won"])
        self.assertEqual(settled["score"], "2:1")
        self.assertEqual(feed["summary"]["won"], 1)
        self.assertEqual(feed["summary"]["pending"], 1)
        self.assertEqual(feed["today"], "2026-12-04")

    def test_legacy_settlement_fields_are_preserved(self):
        feed = build_feed({"picks": [{
            "market": "BTTS_FT", "delivery_status": "sent",
            "date": "2026-12-03", "home": "Old Home", "away": "Old Away",
            "mobile_solo_publishable": True, "settled": True, "won": False, "settled_score": "0:1",
        }]}, datetime(2026, 12, 4, 12, 0, tzinfo=ZoneInfo("Europe/Warsaw")))
        item = feed["singles"][0]
        self.assertTrue(item["settled"])
        self.assertFalse(item["won"])
        self.assertEqual(item["score"], "0:1")


if __name__ == "__main__":
    unittest.main()
