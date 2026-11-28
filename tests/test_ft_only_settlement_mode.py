import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import bot
from bot import BTTS_FT_MARKET, settle_picks


class SettlementMarketIsolationTests(unittest.TestCase):
    def test_ft_only_mode_does_not_touch_legacy_first_half_picks(self):
        state = {"picks": [{
            "key": "legacy:BTTS_HT",
            "market": bot.BTTS_HT_MARKET,
            "delivery_status": "sent",
            "settled": False,
            "home": "Home",
            "away": "Away",
            "kickoff_time": "2026-11-07T10:00:00+01:00",
            "slug": "home-vs-away",
        }]}
        with patch.object(bot, "match_detail") as match_detail, patch.object(bot, "save_state"):
            settle_picks(state, allowed_markets={BTTS_FT_MARKET})
        match_detail.assert_not_called()
        self.assertFalse(state["picks"][0]["settled"])


class PreviousDayBttsFtSettlementTests(unittest.TestCase):
    def test_legacy_single_btts_pick_without_double_id_is_not_settled_or_posted(self):
        tz = ZoneInfo("Europe/Warsaw")
        now = datetime(2026, 11, 10, 23, 30, tzinfo=tz)
        pick = {
            "key": "previous-day:BTTS_FT",
            "market": BTTS_FT_MARKET,
            "delivery_status": "sent",
            "settled": False,
            "home": "Home",
            "away": "Away",
            "league": "League",
            "date": "2026-11-09",
            "kickoff_time": "2026-11-09T20:00:00+01:00",
            "odds": 1.90,
            "stake": 10,
            "telegram_message_id": 456,
        }
        state = {"picks": [pick]}
        with patch.object(bot, "now_local", return_value=now), patch.object(bot, "match_detail") as match_detail, patch.object(bot, "telegram_reply") as reply, patch.object(bot, "save_state"):
            settle_picks(state, allowed_markets={BTTS_FT_MARKET})
        self.assertFalse(pick["settled"])
        match_detail.assert_not_called()
        reply.assert_not_called()


if __name__ == "__main__":
    unittest.main()
