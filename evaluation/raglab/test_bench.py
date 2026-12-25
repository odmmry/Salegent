"""离线实验的计分、数据隔离和重放边界。"""
import unittest
from collections import Counter

from bench import natural, score, rt
from catalog import catalog, sources
from live import valid


class RetrievalTest(unittest.TestCase):
    def test_partial_evidence_is_not_a_complete_result(self):
        row = score(["memory","disk"],["irrelevant","memory","cpu","disk"])
        self.assertEqual((row["hit3"],row["recall3"],row["complete3"],row["mrr3"]),(1,0.5,0,0.5))
        self.assertLess(row["ndcg3"],1)
        self.assertEqual(score(["a","b"],["b","a"])["ndcg3"],1)
        self.assertEqual(score(["a"],[])["complete3"],0)
        with self.assertRaises(ValueError):
            score([],["unknown"])
        with self.assertRaises(ValueError):
            score(["a"],["a","a"])

    def test_fusion_handles_missing_routes_and_ties(self):
        self.assertEqual(rt.fuse([],[]),[])
        self.assertEqual(rt.fuse(["a","b"],["b","a"]),["a","b"])
        self.assertEqual(rt.fuse(["a","b"],["c","b"]),["b","a","c"])

    def test_model_output_must_reference_only_visible_positions(self):
        self.assertTrue(valid("rank",dict(order=[2,1],selected=[]),2))
        for order,selection in [([1,1],[]),([1,2],[3]),([1,True],[1]),([2,1],[1,1]),([1],[])]:
            self.assertFalse(valid("rank",dict(order=order,selected=selection),2))
        self.assertFalse(valid("rewrite",dict(query="new",parts=[" "]),2))

    def test_snapshot_is_isolated_and_labels_are_in_scope(self):
        texts,topics,generated = catalog()
        self.assertFalse(set(texts)&set(rt.DOCS))
        self.assertEqual(set(texts),set(topics))
        self.assertEqual(len(set(texts.values())),len(texts))
        self.assertEqual(len({s["url"] for s in sources()}),len(sources()))
        for cases in (generated,natural()):
            self.assertEqual(len({c.id for c in cases}),len(cases))
            self.assertEqual(len({c.question for c in cases}),len(cases))
            for case in cases:
                self.assertTrue(set(case.gold)<=set(case.pool))
                self.assertLessEqual(len(case.gold),2)
        self.assertTrue(all(set(k.split(".")[0] for k in c.pool)=={c.id.split("-")[0]} for c in generated))
        self.assertEqual(Counter(len(c.gold) for c in generated),{1:192,2:192})
