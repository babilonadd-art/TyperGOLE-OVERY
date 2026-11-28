import unittest

import bot


class TestBTTSValueAssessment(unittest.TestCase):
    def test_detects_large_preliminary_value_edge(self):
        result = bot.btts_value_assessment(0.62, 2.00, 0.80)
        self.assertTrue(result["is_value"])
        self.assertAlmostEqual(result["bookmaker_implied_probability"], 0.50)
        self.assertAlmostEqual(result["fair_odds"], 1.0 / 0.62)
        self.assertAlmostEqual(result["expected_roi"], 0.24)

    def test_rejects_small_edge(self):
        result = bot.btts_value_assessment(0.54, 1.90, 0.90)
        self.assertFalse(result["is_value"])

    def test_rejects_unreliable_sample(self):
        result = bot.btts_value_assessment(0.70, 1.80, 0.30)
        self.assertFalse(result["is_value"])

    def test_invalid_odds_return_none(self):
        self.assertIsNone(bot.btts_value_assessment(0.60, 1.0, 0.9))

    def test_gate_requires_reliability_and_expected_value(self):
        self.assertTrue(bot.btts_value_gate(0.62, 2.00, sample_reliability=0.8))
        self.assertFalse(bot.btts_value_gate(0.62, 2.00, sample_reliability=0.2))


if __name__ == "__main__":
    unittest.main()
