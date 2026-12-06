import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from scripts.publish_mobile_feed import build_feed


class MobileFeedTests(unittest.TestCase):
    def test_solo_feed_contains_only_published_app_picks_and_real_settlements(self):
        state = {"picks": [
            {
                "market": "BTTS_FT", "mobile_solo_publishable": True,
                "delivery_status": "sent", "pick_number": 12,
                "date": "2026-12-05", "kickoff_time": "2026-12-05T18:00:00+01:00",
                "home": "Home Win", "away": "Away Win", "league": "League A", "odds": 1.65,
                "settled": True, "won": True, "settled_score": "2:1",
            },
            {
                "market": "BTTS_FT", "mobile_solo_publishable": True,
                "delivery_status": "sent", "pick_number": 13,
                "date": "2026-12-05", "kickoff_time": "2026-12-05T20:00:00+01:00",
                "home": "Home Loss", "away": "Away Loss", "league": "League B", "odds": 1.80,
                "settled": True, "won": False, "settled_score": "1:0",
            },
            {
                "market": "BTTS_FT", "mobile_solo_publishable": True,
                "delivery_status": "sent", "pick_number": 14,
                "date": "2026-12-06", "kickoff_time": "2026-12-06T19:00:00+01:00",
                "home": "Home Pending", "away": "Away Pending", "league": "League C", "odds": 1.72,
            },
            {
                "market": "BTTS_FT", "delivery_status": "sent",
                "telegram_double_message_id": 777, "home": "Legacy double",
                "away": "Must not appear as SOLO", "date": "2026-12-05",
            },
            {
                "market": "OTHER", "mobile_solo_publishable": True,
                "home": "Wrong market", "away": "No",
            },
        ]}
        now = datetime(2026, 12, 6, 12, 0, tzinfo=ZoneInfo("Europe/Warsaw"))
        feed = build_feed(state, now)
        self.assertEqual(len(feed["singles"]), 3)
        win = next(p for p in feed["singles"] if p["home"] == "Home Win")
        loss = next(p for p in feed["singles"] if p["home"] == "Home Loss")
        pending = next(p for p in feed["singles"] if p["home"] == "Home Pending")
        self.assertEqual((win["result_status"], win["score"]), ("won", "2:1"))
        self.assertEqual((loss["result_status"], loss["score"]), ("lost", "1:0"))
        self.assertEqual(pending["result_status"], "pending")
        self.assertEqual(feed["summary"]["won"], 1)
        self.assertEqual(feed["summary"]["lost"], 1)
        self.assertEqual(feed["summary"]["pending"], 1)
        self.assertEqual(feed["today"], "2026-12-06")

    def test_confirmed_double_leg_result_is_used_for_solo_history(self):
        feed = build_feed({"picks": [{
            "market": "BTTS_FT", "mobile_solo_publishable": True,
            "date": "2026-12-04", "home": "Cup Home", "away": "Cup Away",
            "btts_double_leg_ready": True, "btts_double_leg_won": False,
            "btts_double_leg_score": "1:0",
        }]}, datetime(2026, 12, 6, 12, 0, tzinfo=ZoneInfo("Europe/Warsaw")))
        item = feed["singles"][0]
        self.assertTrue(item["settled"])
        self.assertFalse(item["won"])
        self.assertEqual(item["score"], "1:0")
        self.assertEqual(item["result_status"], "lost")

    def test_unpublished_picks_are_not_exposed(self):
        feed = build_feed({"picks": [{
            "market": "BTTS_FT", "delivery_status": "sent",
            "home": "Not published", "away": "Fixture",
        }]}, datetime(2026, 12, 6, 12, 0, tzinfo=ZoneInfo("Europe/Warsaw")))
        self.assertEqual(feed["singles"], [])


if __name__ == "__main__":
    unittest.main()
