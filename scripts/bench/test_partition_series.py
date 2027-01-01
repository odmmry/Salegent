"""Regression tests for phase histograms, per-purchase attribution and load quality."""

import json
import tempfile
import unittest
from pathlib import Path

from checkout_probe import report
from partition_series import percentile, plan, summarize

DATA = Path(__file__).resolve().parents[2] / "docs/experiments/partition"


def evidence(name):
    run = json.loads((DATA / f"{name}.json").read_text())
    return run, next(p[1:] for p in plan() if p[0] == name)


class ProbeTests(unittest.TestCase):
    def test_published_experiments(self):
        for label, *args in plan():
            with self.subTest(label=label):
                data, _ = evidence(label)
                self.assertEqual(
                    summarize(data, *args)["arrivalQualityOk"], label != "B1"
                )
                self.assertEqual("comparison" in data["probe"], label.endswith("2"))

    def test_tail_selection_precedes_matching(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            (tmp / "timing").mkdir()
            (tmp / "timing" / "jvm0").write_text(
                "- 5 1 0\n1 1 2 0\n2 2 2 1000000\n3 2 3 2000000\n"
            )
            traces = [
                [1, 2, 0, 1, 0, "add"],
                [2, 4, 1, 3, 0, "preview"],
                [3, 4, 0, 2, 0, "confirm"],
            ]
            (tmp / "timings").write_text(json.dumps(traces))
            (tmp / "slots").write_text("[[1,11,111],[0,0,11]]")
            p = report(tmp, 2, {"arrivals": {"rate": 100}, "withDrain": 2})
            self.assertEqual(p["slow"]["matched"], 0)
            self.assertEqual(p["full"]["sums"]["poolMs"], 3)
            self.assertEqual(p["scheduledMs"]["before"], {11: 1, 101: 1})
            self.assertEqual(p["poolMs"], {3: 1})

    def test_percentiles_use_numeric_order(self):
        self.assertEqual(percentile({"100": 1, "20": 1, "5": 98}), 20)
        with self.assertRaises(AssertionError):
            percentile({"-1": 1})

    def test_batch_or_backend_cannot_be_relabelled(self):
        for other in ("C1", "A1"):
            d, _ = evidence("B1")
            args = next(p[1:] for p in plan() if p[0] == other)
            with self.assertRaises(AssertionError):
                summarize(d, *args)

    def test_missing_slow_requests_rejected(self):
        d, args = evidence("B1")
        d["probe"]["slow"]["matched"] = 284
        with self.assertRaises(AssertionError):
            summarize(d, *args)

    def test_planned_time_histogram_recomputed(self):
        d, args = evidence("B1")
        d["arrivals"]["scheduledLatency"]["p99"] += 3
        with self.assertRaises(AssertionError):
            summarize(d, *args)

    def test_telemetry_gaps_are_visible(self):
        for key in ["innodb_row_lock_waits", "Swapins"]:
            d, args = evidence("B1")
            d["samples"][-1][key] = 0
            with self.assertRaises(AssertionError):
                summarize(d, *args)

    def test_mismatched_isolation_or_start_barrier(self):
        for key, value in (("cpus", {}), ("syncMs", 105), ("image", "other")):
            d, args = evidence("B1")
            d["probe"][key] = value
            with self.assertRaises(AssertionError):
                summarize(d, *args)

    def test_misreported_stage_cost(self):
        d, args = evidence("A2")
        d["probe"]["comparison"]["actual"]["perStage"]["add"]["poolMs"] += 2
        with self.assertRaises(AssertionError):
            summarize(d, *args)

    def test_missing_data_and_ordering(self):
        d, args = evidence("A2")
        d["probe"]["comparison"]["planned"]["matched"] = 301
        with self.assertRaises(AssertionError):
            summarize(d, *args)
        d, args = evidence("A2")
        d["probe"]["comparison"]["overlap"] = 301
        with self.assertRaises(AssertionError):
            summarize(d, *args)

    def test_supplement_cannot_modify_primary_totals(self):
        d, args = evidence("C2")
        self.assertEqual(d["probe"]["slow"]["matched"], 300)
        self.assertEqual(d["probe"]["comparison"]["planned"]["matched"], 298)
        summarize(d, *args)
        d["probe"]["comparison"]["earlyMatched"] = 30000
        with self.assertRaises(AssertionError):
            summarize(d, *args)

    def test_no_hiding_late_start(self):
        d, args = evidence("B1")
        self.assertFalse(summarize(d, *args)["arrivalQualityOk"])


if __name__ == "__main__":
    unittest.main()
