"""Fault the saved evidence: missing slots and unmatched receipts cannot silently pass."""

import json
import unittest
from pathlib import Path

from fixed_series import plan, summarize

DATA = Path(__file__).resolve().parents[2] / "docs/experiments/fixed"


def evidence(name):
    result = json.loads((DATA / (name + ".json")).read_text())
    return result, next(p[1:] for p in plan() if p[0] == name)


class FixedSeriesTest(unittest.TestCase):
    def test_expected_trial_outcomes(self):
        for label, *args in plan():
            with self.subTest(label=label):
                result, _ = evidence(label)
                if label == "B2":
                    self.assertEqual(result["arrivals"]["skippedBusy"], 43)
                    with self.assertRaises(AssertionError):
                        summarize(result, *args)
                else:
                    row = summarize(result, *args)
                    self.assertEqual(
                        row["arrivalQualityOk"],
                        label not in {"A1", "B3", "B4", "db-control"},
                    )

    def test_no_missing_starts_or_lost_users(self):
        for field in ("skippedBusy", "skippedLate", "exhausted", "planned"):
            with self.subTest(field=field):
                d, args = evidence("B1")
                d["arrivals"][field] += 1
                with self.assertRaises(AssertionError):
                    summarize(d, *args)

    def test_late_dispatch_stays_visible(self):
        d, args = evidence("A1")
        self.assertFalse(summarize(d, *args)["arrivalQualityOk"])
        d, args = evidence("B1")
        d["windows"][0]["starts"] += 20
        d["windows"][1]["starts"] -= 20
        self.assertFalse(summarize(d, *args)["arrivalQualityOk"])

    def test_incomplete_fallback_evidence_fails(self):
        for key in ("handledWithoutPublishConfirm", "published", "lagP99", "early"):
            with self.subTest(key=key):
                d, args = evidence("B1")
                d["database"][key] += 1
                with self.assertRaises(AssertionError):
                    summarize(d, *args)

    def test_no_relabelled_baseline(self):
        d, _ = evidence("A2")
        _, args = evidence("B1")
        with self.assertRaises(AssertionError):
            summarize(d, *args)

    def test_reject_early_resume(self):
        d, args = evidence("B1")
        d["fault"]["resume"] = 77
        with self.assertRaises(AssertionError):
            summarize(d, *args)

    def test_overlong_pause_rejected_even_when_resume_requested_on_time(self):
        d, args = evidence("B1")
        d["fault"]["resumed"] = 110
        with self.assertRaises(AssertionError):
            summarize(d, *args)

    def test_fresh_confirmation_needs_post_probe_start(self):
        d, args = evidence("db-fast")
        d["fault"]["freshStart"] = d["fault"]["elected"] + 0.001
        with self.assertRaises(AssertionError):
            summarize(d, *args)

    def test_mismatched_election_config_or_data(self):
        for key in ("fastElection", "waitWriter"):
            with self.subTest(key=key):
                d, args = evidence("db-fast")
                d["fault"][key] = not d["fault"][key]
                with self.assertRaises(AssertionError):
                    summarize(d, *args)
        d, args = evidence("db-control")
        d["fault"]["comparedRows"]["orders"] -= 1
        with self.assertRaises(AssertionError):
            summarize(d, *args)


if __name__ == "__main__":
    unittest.main()
