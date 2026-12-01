import unittest

import bot


def profile(*, played=8, btts=0.5, last5=2, last5_played=5,
            goals_for=1.2, goals_against=1.2, last5_for=1.2,
            last5_against=1.2):
    return {
        "played": played,
        "btts": btts,
        "last5": last5,
        "last5_played": last5_played,
        "goals_for_avg": goals_for,
        "goals_against_avg": goals_against,
        "last5_goals_for_avg": last5_for,
        "last5_goals_against_avg": last5_against,
        "shots_sample": 0, "shots_avg": None,
        "shots_on_target_sample": 0, "shots_on_target_avg": None,
        "corners_sample": 0, "corners_avg": None,
    }


class BttsProbabilityTests(unittest.TestCase):
    def test_estimate_is_bounded_and_finite(self):
        overall = profile()
        result = bot.btts_probability_estimate(overall, overall, overall, overall)
        self.assertTrue(0.01 <= result["probability"] <= 0.90)
        self.assertTrue(0.0 <= result["reliability"] <= 1.0)

    def test_tiny_sample_is_shrunk_toward_neutral(self):
        tiny = profile(played=1, btts=1.0, last5=1, last5_played=1,
                       goals_for=4.0, goals_against=0.0,
                       last5_for=4.0, last5_against=0.0)
        neutral = profile(played=0, btts=0.5, last5=0, last5_played=0)
        result = bot.btts_probability_estimate(tiny, tiny, tiny, tiny)
        self.assertLess(abs(result["probability"] - 0.5), 0.20)

    def test_strong_two_way_attack_ranks_above_low_scoring_profiles(self):
        strong = profile(played=12, btts=0.75, last5=4, last5_played=5,
                         goals_for=2.0, goals_against=1.6,
                         last5_for=2.0, last5_against=1.6)
        weak = profile(played=12, btts=0.20, last5=1, last5_played=5,
                       goals_for=0.7, goals_against=0.5,
                       last5_for=0.7, last5_against=0.5)
        high = bot.btts_probability_estimate(strong, strong, strong, strong)
        low = bot.btts_probability_estimate(weak, weak, weak, weak)
        self.assertGreater(high["probability"], low["probability"])

    def test_missing_venue_sample_does_not_create_false_reliability(self):
        overall = profile(played=10, btts=0.6)
        venue = profile(played=0, btts=0.5)
        result = bot.btts_probability_estimate(overall, overall, venue, venue)
        self.assertLess(result["reliability"], 1.0)


if __name__ == "__main__":
    unittest.main()
