import unittest
from llt.bit_replay_stats import wilson, summarize, verdict

class TestBitReplayStats(unittest.TestCase):
    def test_wilson_edge_cases(self):
        # wilson(0,0) == [0.0,0.0]
        self.assertEqual(wilson(0, 0), [0.0, 0.0])
        # wilson(5,5) == [0.566,1.0]
        self.assertEqual(wilson(5, 5), [0.566, 1.0])
        # wilson(1,2) == [0.095,0.905]
        self.assertEqual(wilson(1, 2), [0.095, 0.905])

    def test_summarize_sample_data(self):
        ROWS = [
            {"arm": "B", "case": "c1", "held_out": True, "outcome": "pass", "attempts": 2, "repeat": True},
            {"arm": "B", "case": "c2", "held_out": True, "outcome": "fail", "attempts": 3, "repeat": True},
            {"arm": "B", "case": "c3", "held_out": True, "outcome": "timeout", "attempts": 3, "repeat": False},
            {"arm": "B", "case": "c0", "held_out": False, "outcome": "pass", "attempts": 1, "repeat": False},
            {"arm": "C", "case": "c1", "held_out": True, "outcome": "pass", "attempts": 1, "repeat": False},
            {"arm": "C", "case": "c2", "held_out": True, "outcome": "pass", "attempts": 2, "repeat": False},
            {"arm": "C", "case": "c3", "held_out": True, "outcome": "empty", "attempts": 3, "repeat": True},
            {"arm": "A", "case": "c1", "held_out": True, "outcome": "error", "attempts": 1, "repeat": False},
        ]
        expected = {
            "excluded": 1,
            "arms": {
                "A": {
                    "n": 1,
                    "passed": 0,
                    "pass_rate": 0.0,
                    "pass_ci": [0.0, 0.793],
                    "repeats": 0,
                    "mean_attempts_to_pass": None,
                    "non_pass": {"fail": 0, "timeout": 0, "empty": 0, "error": 1}
                },
                "B": {
                    "n": 3,
                    "passed": 1,
                    "pass_rate": 0.333,
                    "pass_ci": [0.061, 0.792],
                    "repeats": 2,
                    "mean_attempts_to_pass": 2.0,
                    "non_pass": {"fail": 1, "timeout": 1, "empty": 0, "error": 0}
                },
                "C": {
                    "n": 3,
                    "passed": 2,
                    "pass_rate": 0.667,
                    "pass_ci": [0.208, 0.939],
                    "repeats": 1,
                    "mean_attempts_to_pass": 1.5,
                    "non_pass": {"fail": 0, "timeout": 0, "empty": 1, "error": 0}
                }
            }
        }
        self.assertEqual(summarize(ROWS), expected)

    def test_verdict_logic(self):
        # (1) Sample data verdict: benefit True
        s1 = {
            "excluded": 1,
            "arms": {
                "A": {"n": 1, "passed": 0, "pass_rate": 0.0, "pass_ci": [0.0, 0.793], "repeats": 0, "mean_attempts_to_pass": None, "non_pass": {"fail": 0, "timeout": 0, "empty": 0, "error": 1}},
                "B": {"n": 3, "passed": 1, "pass_rate": 0.333, "pass_ci": [0.061, 0.792], "repeats": 2, "mean_attempts_to_pass": 2.0, "non_pass": {"fail": 1, "timeout": 1, "empty": 0, "error": 0}},
                "C": {"n": 3, "passed": 2, "pass_rate": 0.667, "pass_ci": [0.208, 0.939], "repeats": 1, "mean_attempts_to_pass": 1.5, "non_pass": {"fail": 0, "timeout": 0, "empty": 1, "error": 0}}
            }
        }
        self.assertEqual(verdict(s1), {"benefit": True, "reason": "C repeats fewer targeted failures without losing completion"})

        # (3) Missing arm B or C
        s2 = {"arms": {"A": {}}}
        self.assertEqual(verdict(s2), {"benefit": False, "reason": "missing arm B or C"})

        # (4) C needs more attempts to pass
        # B mean 1.0, C mean 2.0
        s3 = {
            "arms": {
                "B": {"repeats": 2, "pass_rate": 0.5, "mean_attempts_to_pass": 1.0},
                "C": {"repeats": 1, "pass_rate": 0.5, "mean_attempts_to_pass": 2.0}
            }
        }
        self.assertEqual(verdict(s3), {"benefit": False, "reason": "C needs more attempts to pass"})

        # (5) C completes fewer cases
        # B pass_rate 0.5, C pass_rate 0.4
        s4 = {
            "arms": {
                "B": {"repeats": 2, "pass_rate": 0.5, "mean_attempts_to_pass": 1.0},
                "C": {"repeats": 1, "pass_rate": 0.4, "mean_attempts_to_pass": 1.0}
            }
        }
        self.assertEqual(verdict(s4), {"benefit": False, "reason": "C completes fewer cases"})

        # C does not repeat fewer targeted failures
        # B repeats 1, C repeats 1
        s5 = {
            "arms": {
                "B": {"repeats": 1, "pass_rate": 0.5, "mean_attempts_to_pass": 1.0},
                "C": {"repeats": 1, "pass_rate": 0.5, "mean_attempts_to_pass": 1.0}
            }
        }
        self.assertEqual(verdict(s5), {"benefit": False, "reason": "C does not repeat fewer targeted failures"})

if __name__ == "__main__":
    unittest.main()
