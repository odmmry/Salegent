"""Reject mislabelled experiments and missing timings."""

import json
import unittest
from pathlib import Path

from dispatch_series import plan, summarize

DATA = Path(__file__).resolve().parents[2] / "docs/experiments/dispatch"


def trial(name):
    return json.loads((DATA / f"{name}.json").read_text()), next(
        p[1:] for p in plan() if p[0] == name
    )


class DispatchTests(unittest.TestCase):
    def test_abba_trials(self):
        self.assertEqual([p[0] for p in plan("cart")], ["A1", "B1", "B2", "A2"])
        for name, *args in plan("cart"):
            data, _ = trial(name)
            self.assertTrue(summarize(data, *args)["arrivalQualityOk"])

    def test_missed_arrivals_are_rejected(self):
        data, args = trial("C1")
        data["arrivals"]["skippedBusy"] = 1
        with self.assertRaises(AssertionError):
            summarize(data, *args)

    def test_database_counts_cannot_disappear(self):
        for kind in ("cartList", "addItem", "claim", "replay"):
            with self.subTest(kind=kind):
                data, args = trial("A1")
                data["dispatch"]["engine"][kind]["calls"] -= 1
                with self.assertRaises(AssertionError):
                    summarize(data, *args)

    def test_wrong_mapping_and_tag(self):
        data, args = trial("B1")
        data["dispatch"]["engine"]["cartList"]["rowsSent"] = 90000
        with self.assertRaises(AssertionError):
            summarize(data, *args)
        data, args = trial("B1")
        data["dispatch"]["baseline"] = True
        with self.assertRaises(AssertionError):
            summarize(data, *args)

    def test_mapper_accounting(self):
        data, args = trial("A1")
        data["dispatch"]["all"]["add"]["cartList"]["mean"] += 1
        with self.assertRaises(AssertionError):
            summarize(data, *args)

    def test_queue_or_slow_trace_missing(self):
        for metric in ("dispatch", "finish", "proxy", "socket"):
            data, args = trial("B2")
            del data["dispatch"]["tail"]["add"][metric]
            with self.assertRaises(AssertionError):
                summarize(data, *args)
        data, args = trial("B1")
        data["dispatch"]["tail"]["matched"] = 284
        with self.assertRaises(AssertionError):
            summarize(data, *args)

    def test_bad_compiler_data(self):
        data, args = trial("C1")
        data["compiler"]["nodes"][1][0][1] = 4
        with self.assertRaises(AssertionError):
            summarize(data, *args)
        data, args = trial("C1")
        data["compiler"]["nodes"][2][-1][4] = 0
        with self.assertRaises(AssertionError):
            summarize(data, *args)

    def test_remote_is_a_separate_series(self):
        data, args = trial("A2")
        data["probe"]["transport"] = "lan-tls"
        with self.assertRaises(AssertionError):
            summarize(data, *args)


if __name__ == "__main__":
    unittest.main()
