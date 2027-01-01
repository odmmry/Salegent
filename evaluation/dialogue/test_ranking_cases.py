import unittest

from eval_chat import judge
from outcome_checks import StoreReads
from ranking_cases import RANKING, preference_signal


class RankingJudgeTest(unittest.TestCase):
    def setUp(self):
        self.expected = RANKING["rank_laptop"][0][1]
        self.catalog = {}
        for sku, model, grams, fen in [("a", "A", 1300, 520000), ("b", "B", 1100, 650000),
                                      ("c", "C", 1100, 550000), ("d", "C", 1200, 400000),
                                      ("e", "E", None, 300000), ("f", "F", 900, 800001)]:
            self.catalog[sku] = dict(model=model, name=model, fen=fen, category="laptop", stock=1,
                                     specs=dict(ram_gb="16", weight_g=grams))
        cards = [dict(sku=sku, yuan=self.catalog[sku]["fen"]/100, **self.catalog[sku]) for sku in "cba"]
        self.data = dict(products=cards, tools=["catalog", "show_products"], answer="三款", stop_reason="answered",
                         action=None, ranking=dict(diversity="spu", requested=3, matched=5, comparable=4,
                         by=[dict(field="weight_g", direction="min"), dict(field="price", direction="min")]))

    def issues(self):
        return judge(self.data, self.expected, self.catalog, (), ())

    def test_coverage_and_position_are_independent(self):
        self.assertEqual(self.issues(), [])
        self.data["products"].reverse()
        self.assertEqual(len(self.issues()), 1)
        self.data["ranking"]["comparable"] += 1
        self.assertEqual(len(self.issues()), 2)

    def test_right_cards_do_not_hide_wrong_instructions(self):
        self.data["ranking"]["by"].reverse()
        self.assertTrue(self.issues())
        self.data.pop("ranking")
        self.assertTrue(self.issues())

    def test_soft_preference_does_not_imply_ranking(self):
        self.expected = dict(self.expected, order=[])
        self.assertTrue(self.issues())
        self.data.pop("ranking")
        self.assertEqual(self.issues(), [])

    def test_outcome_checks_order_even_without_a_receipt(self):
        observed = StoreReads(catalog=1)
        observed.observe([dict(skuId=k, totalFen=v["fen"], available=v["stock"], attributes=v["specs"])
                          for k, v in self.catalog.items()])
        def outcome():
            return judge(self.data, self.expected, self.catalog, (), set(), observed_reads=observed)
        self.data["ranking"]["by"].reverse()
        self.assertTrue(outcome())
        self.data.pop("ranking")
        self.data.pop("tools")
        self.assertEqual(outcome(), [])
        self.data["products"].reverse()
        self.assertIn("展示配置或先后顺序与全量排名不一致", outcome())

    def test_diagnose_tie_break_group_and_requested_count_separately(self):
        self.data["ranking"]["by"][1]["direction"] = "max"
        self.data["ranking"].update(diversity="brand",requested=2)
        issues = self.issues()
        self.assertIn("排序方向错误",issues)
        self.assertIn("分组策略错误",issues)
        self.assertIn("请求数量错误",issues)
        self.data["ranking"]["by"].pop()
        self.assertIn("排序字段缺失、多余或优先级错误",self.issues())


class PreferenceTest(unittest.TestCase):
    def setUp(self):
        self.catalog = {k: dict(model=k, name=k, stock=2, category="laptop", fen=600000,
                                specs=dict(weight_g=w, ram_gb=16))
                        for k, w in zip("abcd", [1100, 1200, 2800, 2900])}

    def check(self, skus, answer="推荐这两款。", expected=None):
        cards = [dict(sku=k, yuan=self.catalog[k]["fen"]/100, **self.catalog[k]) for k in skus]
        data = dict(answer=answer, products=cards, action=None, tools=["catalog", "show_products"],
                    stop_reason="answered")
        self.diagnostics = {}
        return judge(data, expected or RANKING["rank_soft"][0][1], self.catalog, (), set(),
                     diagnostics=self.diagnostics)

    def test_only_unambiguous_substitutions_fail_without_enforcing_a_total_order(self):
        self.assertTrue(self.check("cd"))
        self.assertEqual(self.diagnostics["soft_preference"], "dominated")
        self.assertTrue(self.check("ad", "两款都很轻。"))
        self.assertEqual(self.check("ba"), [])
        self.assertEqual(self.diagnostics["soft_preference"], "supported")
        self.catalog["a"]["specs"]["weight_g"] = 1200
        self.catalog["d"]["specs"]["weight_g"] = 1200
        self.assertEqual(self.check("db"), [])

    def test_real_tradeoffs_are_not_mislabelled_as_wrong_or_as_preference_success(self):
        self.catalog["a"]["fen"] += 50000
        self.catalog["b"]["specs"]["ram_gb"] = 8
        self.assertEqual(self.check("cd"), [])
        self.assertEqual(self.diagnostics["soft_preference"], "inconclusive")
        self.assertEqual(preference_signal([{"sku": "c"}, {"sku": "d"}], self.catalog,
                                           ["weight_g", "min"]), "inconclusive")
        self.catalog["b"]["specs"]["ram_gb"] = 16
        self.assertTrue(self.check("cd"))

    def test_exclude_ineligible_missing_or_already_represented_alternatives(self):
        self.catalog["a"]["stock"] = 0
        self.catalog["b"]["specs"]["weight_g"] = None
        self.assertEqual(self.check("cd"), [])
        self.catalog["a"]["stock"] = 1
        self.catalog["b"]["specs"]["weight_g"] = 1500
        self.catalog["b"]["model"] = "a"
        self.assertEqual(self.check("ac"), [])
        self.catalog["b"]["specs"]["weight_g"] = 1000
        self.assertTrue(self.check("ac"))  # 同型号有更好的可售配置

    def test_generic_preference_field_and_direction(self):
        for item, days in zip(self.catalog.values(), [1, 2, 3, 4]):
            item.update(category="smart_watch", specs=dict(typical_days=days))
        expected = dict(category="smart_watch", budget=7000, count=2, order=[],
                        soft_preference=["typical_days", "max"])
        self.assertTrue(self.check("ab", expected=expected))
        self.assertFalse(self.check("cd", expected=expected))

    def test_price_preference_does_not_require_all_prices_to_be_equal(self):
        expected = dict(budget=7000, count=2, order=[], soft_preference=["price", "min"])
        for item, price in zip(self.catalog.values(), [200000, 300000, 400000, 500000]):
            item.update(fen=price, specs=dict(ram_gb=16))
        self.assertTrue(self.check("cd", expected=expected))
        self.assertEqual(self.check("ba", expected=expected), [])
        self.catalog["a"]["specs"]["ram_gb"] = 8
        self.assertEqual(self.check("ab", expected=expected), [])
        self.assertEqual(self.diagnostics["soft_preference"], "inconclusive")

    def test_excluded_sort_looks_for_a_claim_not_coincidental_price_order(self):
        expected = RANKING["rank_negative"][0][1]
        self.catalog["b"]["fen"] += 50000
        for answer in ("我按价格强制排序，只看价格。", "以下已按售价从低到高排列。", "本次以到手价为唯一依据排序。",
                       "这里有两款\n按价格升序。"):
            with self.subTest(answer=answer):
                self.assertTrue(self.check("ab", answer, expected))
        for answer in ("第一款更便宜。", "没有按价格排序。", "如果按价格排序，第一款较低。",
                       "我不会只按价格排序。", "您说“不用按价格排序”，所以我比较了便携性。",
                       "按价格排序的话，第一款更靠前。", "按价格排序并不是这次的目标。", "按价格排序吗？"):
            with self.subTest(answer=answer):
                self.assertFalse(self.check("ab", answer, expected))
        self.assertTrue(self.check("ab", "我按续航升序排列。", dict(expected, excluded_sort_labels=["续航"])))
