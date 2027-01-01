"""Regression checks for the actual aggregate evidence and several invalid variants."""

import json
import subprocess
import unittest
from pathlib import Path

import group_lab
from chain_summary import summarize
from verify_chain import check

ROOT = Path(__file__).resolve().parents[2] / "docs/experiments"


def read(name):
    return json.loads((ROOT / name).read_text())


class ElectionTests(unittest.TestCase):
    def test_no_writer_when_only_reachable_node_is_read_only(self):
        def probe(i, statement):
            self.assertIn("MEMBER_ROLE='PRIMARY'", statement)
            self.assertIn("MEMBER_STATE='ONLINE'", statement)
            self.assertIn("@@super_read_only=0", statement)
            if i == 0:
                raise subprocess.CalledProcessError(1, "mysql")
            if i == 1:
                raise subprocess.TimeoutExpired("mysql", 1)
            return "0"

        self.assertIsNone(group_lab.writer(probe))

    def test_router_can_use_either_survivor(self):
        for winner in (1, 2):
            self.assertEqual(
                group_lab.writer(lambda i, _, w=winner: str(int(i == w))), winner
            )

    def test_acknowledged_totals_alone_do_not_pass(self):
        for key in ("online", "replicaOrders", "writesObserved", "newServer"):
            with self.subTest(key=key):
                run = read("resilience/election128.json")
                run["fault"][key] = 0
                with self.assertRaises(AssertionError):
                    check(run)

    def test_reject_incomplete_post_election_comparison(self):
        for table in ("outbox", "receipts", "orders", "inventory"):
            with self.subTest(table=table):
                run = read("resilience/election512.json")
                run["fault"]["comparedRows"][table] -= 1
                with self.assertRaises(AssertionError):
                    check(run)


class EvidenceTests(unittest.TestCase):
    def test_unhealthy_runs_remain_rejected(self):
        for path in ("mq-first", "mq-long", "switch-first"):
            with self.subTest(path=path), self.assertRaises(AssertionError):
                check(read(f"chain/{path}.json"))

    def test_slow_sample_must_match(self):
        run = read("resilience/after.json")
        run["tail"]["matched"] //= 2
        with self.assertRaises(AssertionError):
            check(run)

    def test_five_minutes_exclude_drain(self):
        run = read("resilience/five.json")
        self.assertEqual(run["width"], 512)
        self.assertEqual(run["seconds"], 300)
        self.assertEqual(run["config"]["mode"], "mq")
        report = summarize(run)
        self.assertEqual(len(report["minutes"]), 5)
        self.assertEqual(sum(m["orders"] for m in report["minutes"]), run["orders"])
        self.assertGreater(report["final"]["s"], 300)
        self.assertLess(report["lastHalf"]["to"], 300)
        self.assertGreater(report["lastHalf"]["from"], 149)
        self.assertGreater(report["lastHalf"]["created"], 0)
        self.assertEqual(report["final"]["handled"], run["withDrain"])

    def test_publishing_without_consumption_does_not_pass(self):
        run = read("resilience/after.json")
        run["handlers"]["processed"] -= 1
        with self.assertRaises(AssertionError):
            check(run)


if __name__ == "__main__":
    unittest.main()
