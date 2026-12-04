import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from scripts.publish_mobile_feed import build_feed


class MobileFeedTests(unittest.TestCase):
    def test_only_complete_published_doubles_are_exposed(self):
        state = {"picks": [
            {
                "market": "BTTS_FT", "delivery_status": "sent",
                "telegram_double_message_id": 101, "telegram_double_number": 1,
                "date": "2026-12-04", "kickoff_time": "2026-12-04T18:00:00+01:00",
                "home": "Home A", "away": "Away A", "league": "League A", "odds": 1.5,
                "pick_number": 1,
            },
            {
                "market": "BTTS_FT", "delivery_status": "sent",
                "telegram_double_message_id": 101, "telegram_double_number": 1,
                "date": "2026-12-04", "kickoff_time": "2026-12-04T20:00:00+01:00",
                "home": "Home B", "away": "Away B", "league": "League B", "odds": 2.0,
                "pick_number": 2,
            },
            {
                "market": "BTTS_FT", "delivery_status": "sent",
                "telegram_double_message_id": 202, "telegram_double_number": 2,
                "date": "2026-12-04", "home": "Unpaired", "away": "Fixture", "odds": 1.8,
            },
            {
                "market": "BTTS_FT", "delivery_status": "sent",
                "home": "Single", "away": "Pick", "odds": 1.7,
            },
        ]}
        now = datetime(2026, 12, 4, 12, 0, tzinfo=ZoneInfo("Europe/Warsaw"))
        feed = build_feed(state, now)
        self.assertEqual(len(feed["doubles"]), 1)
        self.assertEqual(len(feed["doubles"][0]["legs"]), 2)
        self.assertEqual(feed["doubles"][0]["combined_odds"], 3.0)
        self.assertEqual(feed["doubles"][0]["status"], "pending")
        self.assertEqual(feed["today"], "2026-12-04")

    def test_settled_double_is_marked_as_settled(self):
        picks = []
        for i in range(2):
            picks.append({
                "market": "BTTS_FT", "delivery_status": "sent",
                "telegram_double_message_id": 303, "telegram_double_number": 3,
                "date": "2026-12-03", "kickoff_time": f"2026-12-03T1{i}:00:00+01:00",
                "home": f"Home {i}", "away": f"Away {i}", "odds": 1.6,
                "settled": True, "btts_double_leg_ready": True,
                "btts_double_leg_won": True, "btts_double_leg_score": "2:1",
            })
        feed = build_feed({"picks": picks}, datetime(2026, 12, 4, 12, 0, tzinfo=ZoneInfo("Europe/Warsaw")))
        self.assertEqual(feed["doubles"][0]["status"], "settled")
        self.assertTrue(feed["doubles"][0]["won"])


if __name__ == "__main__":
    unittest.main()
