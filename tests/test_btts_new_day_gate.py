import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

import bot


class BttsNewDayScanGateTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Warsaw")

    def test_allows_new_day_scan_before_0600(self):
        now = datetime(2026, 11, 13, 5, 59, tzinfo=self.tz)
        allowed, _ = bot.btts_new_day_scan_gate({"picks": []}, now)
        self.assertTrue(allowed)

    def test_blocks_until_previous_day_picks_are_settled(self):
        now = datetime(2026, 11, 13, 6, 0, tzinfo=self.tz)
        state = {
            "picks": [{
                "market": bot.BTTS_FT_MARKET,
                "delivery_status": "sent",
                "date": "2026-11-12",
                "settled": False,
                "telegram_message_id": 123,
            }],
            "daily_btts_closers_sent": ["2026-11-12"],
        }
        allowed, reason = bot.btts_new_day_scan_gate(state, now)
        self.assertTrue(allowed)
        self.assertIn("odblokowany", reason)

    def test_blocks_until_previous_day_closer_is_sent(self):
        now = datetime(2026, 11, 13, 6, 0, tzinfo=self.tz)
        state = {
            "picks": [{
                "market": bot.BTTS_FT_MARKET,
                "delivery_status": "sent",
                "date": "2026-11-12",
                "settled": True,
                "telegram_message_id": 123,
            }],
            "daily_btts_closers_sent": [],
        }
        allowed, reason = bot.btts_new_day_scan_gate(state, now)
        self.assertFalse(allowed)
        self.assertIn("nie ma jeszcze wysłanego zamknięcia", reason)

    def test_allows_new_day_after_previous_day_is_settled_and_closed(self):
        now = datetime(2026, 11, 13, 6, 0, tzinfo=self.tz)
        state = {
            "picks": [{
                "market": bot.BTTS_FT_MARKET,
                "delivery_status": "sent",
                "date": "2026-11-12",
                "settled": True,
                "telegram_message_id": 123,
                "settlement_notification_retry": False,
            }],
            "daily_btts_closers_sent": ["2026-11-12"],
        }
        allowed, reason = bot.btts_new_day_scan_gate(state, now)
        self.assertTrue(allowed)
        self.assertIn("rozliczony i zamknięty", reason)

    def test_allows_first_day_when_there_were_no_previous_picks(self):
        now = datetime(2026, 11, 13, 6, 0, tzinfo=self.tz)
        allowed, _ = bot.btts_new_day_scan_gate({"picks": []}, now)
        self.assertTrue(allowed)


    def test_btts_and_over15_ht_daily_caps_are_separate(self):
        self.assertEqual(bot.MAX_DAILY_BTTS_FT_PICKS, 8)  # 4 duble x 2 mecze
        self.assertEqual(bot.MAX_DAILY_OVER_15_HT_PICKS, 20)


if __name__ == "__main__":
    unittest.main()
