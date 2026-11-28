import unittest
from unittest.mock import patch

import bot


class BttsDoubleSettlementNumberTests(unittest.TestCase):
    def test_settlement_uses_double_number_not_individual_pick_number(self):
        legs = [
            {
                "market": bot.BTTS_FT_MARKET,
                "delivery_status": "sent",
                "settled": False,
                "btts_double_leg_ready": True,
                "btts_double_leg_won": False,
                "btts_double_leg_score": "1-0",
                "btts_double_leg_period": "FT",
                "telegram_double_number": 2,
                "telegram_double_message_id": 856,
                "pick_number": 3,
                "home": "Home A",
                "away": "Away A",
                "odds": 1.80,
            },
            {
                "market": bot.BTTS_FT_MARKET,
                "delivery_status": "sent",
                "settled": False,
                "btts_double_leg_ready": True,
                "btts_double_leg_won": True,
                "btts_double_leg_score": "2-1",
                "btts_double_leg_period": "FT",
                "telegram_double_number": 2,
                "telegram_double_message_id": 856,
                "pick_number": 9,
                "home": "Home B",
                "away": "Away B",
                "odds": 1.70,
            },
        ]
        state = {"picks": legs}

        with patch.object(bot, "telegram_reply") as reply, patch.object(bot, "save_state"):
            bot.finalize_btts_double_settlements(state)

        reply.assert_called_once()
        message = reply.call_args.args[0]
        self.assertIn("DUBEL NR 2", message)
        self.assertNotIn("TYP NR", message)
        self.assertNotIn("NR 3", message)
        self.assertNotIn("NR 9", message)
        self.assertEqual(reply.call_args.kwargs["reply_to_message_id"], 856)
        self.assertTrue(all(leg["settled"] for leg in legs))


if __name__ == "__main__":
    unittest.main()
