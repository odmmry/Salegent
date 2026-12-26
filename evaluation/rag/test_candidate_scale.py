"""扩容实验的数据边界和位置对照，无需模型或网络。"""
from collections import Counter, defaultdict
import json
import unittest

from eval_candidate_scale import BASE, SIZES, catalog, expanded_sources, pools, positions


class ScaleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        old, new = expanded_sources()
        cls.records = {s["id"]:s for s in old + new}
        cls.texts, _, cls.cases = catalog(cls.records.values())
        cls.by_source = defaultdict(list)
        for key in cls.texts:
            cls.by_source[key.split(".")[0]].append(key)

    def test_original_cases_and_new_sources(self):
        original = [json.loads(s) for s in BASE.read_text().splitlines()]
        self.assertEqual(len(original), 384)
        for c, r in zip(self.cases[:len(original)], original, strict=True):
            self.assertEqual((c.id,c.question,c.gold,c.pool), tuple(r[k] for k in ("id","question","gold","pool")))
        self.assertEqual(len(set(self.texts.values())), len(self.texts))
        self.assertEqual(len({c.question for c in self.cases}), len(self.cases))
        self.assertEqual(Counter(len(c.gold) for c in self.cases), {1:436, 2:436})

    def test_nested_windows_and_positions(self):
        for c in self.cases:
            previous = set(c.gold)
            for size, keys in zip(SIZES, pools(c,self.records,self.by_source), strict=True):
                self.assertEqual(len(keys), size)
                self.assertEqual(len(set(keys)), size)
                self.assertTrue(previous <= set(keys))
                previous = set(keys)
                if len(c.pool) <= size:
                    self.assertTrue(set(c.pool) <= previous)
                other = [k for k in keys if k not in c.gold]
                for name, order in positions(keys, c.gold).items():
                    start = {"start":0, "middle":len(other)//2, "end":len(other)}[name]
                    self.assertEqual(order[start:start+len(c.gold)], c.gold)
                    self.assertEqual(order[:start]+order[start+len(c.gold):], other)
