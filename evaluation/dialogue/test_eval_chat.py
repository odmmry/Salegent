"""评测器的反例测试。不访问商城、会话库或模型。"""
import unittest

from eval_chat import CASES, ShoppingHistory, judge
from outcome_checks import StoreReads


class JudgeTest(unittest.TestCase):
    def setUp(self):
        self.catalog = {sku: dict(name=name, model=model, category="laptop", fen=280000, stock=2,
                                  specs={"os":"Windows 11", "ram_gb":"16"})
                        for sku, name, model in [("a", "A", "1"), ("b", "A", "1"), ("c", "C", "2")]}
        self.card = dict(sku="a", name="A", category="laptop", stock=2, yuan=2800, specs=self.catalog["a"]["specs"])
        self.data = dict(products=[self.card], answer="以下一款", stop_reason="answered", action=None,
                         tools=["catalog","show_products"])

    def check_case(self, case, index=-1, previous=(), seen=()):
        return judge(self.data, CASES[case][index][1], self.catalog, previous, seen)

    def test_inspection_does_not_replace_recommendations_or_accepted_purchase_target(self):
        first, second = self.card, dict(self.card, sku="c", name="C")
        offer = dict(self.data, products=[first, second])
        stock = dict(self.data, products=[second], answer="库存 2件",
                     fact_refs=[dict(ref="product_1.stock", sku="c", display="库存 2件")])
        for case, right, wrong in [("original_after_stock", first, second),
                                   ("inspected_after_stock", second, first)]:
            with self.subTest(case=case):
                state = ShoppingHistory()
                initial, inspect, purchase = (e for _, e in CASES[case])
                self.assertEqual(state.judge_turn(offer, initial, self.catalog), [])
                self.assertEqual(state.judge_turn(stock, inspect, self.catalog), [])
                self.assertEqual((state.recommended, state.inspected), (("a", "c"), "c"))
                self.assertEqual(state.seen, {"1", "2"})
                buy = dict(self.data, action="purchase", preview_active=True, stop_reason="preview",
                           tools=["prepare_purchase"], products=[wrong])
                self.assertIn("预览与指定配置不一致", state.judge_turn(buy, purchase, self.catalog))
                buy["products"] = [right]
                self.assertEqual(state.judge_turn(buy, purchase, self.catalog), [])
                self.assertEqual(state.recommended, ("a", "c"))
                self.assertEqual(state.judge_turn(dict(offer, products=[second, first]), initial, self.catalog), [])
                self.assertEqual((state.recommended, state.inspected), (("c", "a"), None))

    def test_outcome_uses_observed_business_reads_and_still_checks_facts_and_side_effects(self):
        expected = CASES["budget"][-1][1]
        self.data["tools"] = ["other_catalog_impl"]
        self.assertIn("未查询实时目录", self.check_case("budget"))
        counts_only = judge(self.data, expected, self.catalog, (), set(), observed_reads={"catalog": 1})
        self.assertIn("缺少本轮与展示配置一致的商城读取证据", counts_only)
        def outcome(**observed):
            reads = StoreReads(observed)
            reads.observe(dict(skuId="a", totalFen=280000, available=2, attributes={"os":"Windows 11", "ram_gb":"16"}))
            return judge(self.data, expected, self.catalog, (), set(), observed_reads=reads)

        self.assertEqual(outcome(catalog=1, schema=1), [])
        del self.data["tools"]
        self.assertEqual(outcome(catalog=1), [])
        self.assertTrue(outcome(schema=1))
        self.assertTrue(outcome(catalog=1, delivery=1))
        self.assertTrue(outcome(catalog=1, write=1))
        self.data["preview_active"] = True
        self.assertTrue(outcome(catalog=1))
        self.data["preview_active"] = False
        self.card["yuan"] = 1
        self.assertIn("卡片与目录快照不一致", outcome(catalog=1))

    def test_inspection_needs_the_exact_card_and_its_live_stock(self):
        self.data.update(answer="库存 2件", fact_refs=[dict(ref="product_1.stock", sku="a", display="库存 2件")])
        def issues(order=("b", "a")):
            return self.check_case("original_after_stock", 1, previous=order)
        self.assertFalse(issues())
        self.assertIn("核价卡片指向错误的配置", issues(("a", "b")))
        self.data["fact_refs"][0]["sku"] = "b"
        self.assertIn("未引用该配置的实时库存", issues())
        self.data["fact_refs"][0].update(sku="a", display="库存 12件")
        self.data["answer"] = "库存 12件"
        self.assertIn("未引用该配置的实时库存", issues())

    def test_clarification_must_not_guess_the_storage_requirement(self):
        self.data.update(products=[], answer="请问是哪个版本？", tools=[], stop_reason="clarify")
        self.assertFalse(self.check_case("guide_after_version_reply", 0))
        self.data["answer"] = "版本未确认，应该要 30GB。"
        self.assertTrue(self.check_case("guide_after_version_reply", 0))

    def test_missing_requirement_can_be_natural_but_must_not_invent_figures(self):
        self.data.update(products=[], tools=["search_guide","cite_guide"], stop_reason="clarify")
        for text in ("查不到这个版本的最低容量要求。", "现有资料不足以给出具体数字。"):
            self.data["answer"] = text
            self.assertFalse(self.check_case("rag_disk"))
            self.data["answer"] += "但最低为 32GB。"
            self.assertTrue(self.check_case("rag_disk"))
        self.data["answer"] = "推荐先看看其他商品。"
        self.assertTrue(self.check_case("rag_disk"))

    def test_wrong_threshold_and_storage(self):
        self.data.update(products=[],stop_reason="empty",tools=["catalog"],
                         adjustments=[dict(field="budget_yuan",value=7499)])
        self.assertTrue(self.check_case("disk_revise",0))
        self.data["adjustments"].append(dict(field="ssd_label",value=256))
        self.assertFalse(self.check_case("disk_revise",0))
        self.data.update(products=[self.card],stop_reason="answered",tools=["catalog","show_products"])
        self.card["specs"].update(os="macOS",ssd_label="128GB")
        self.assertTrue(self.check_case("disk_revise"))
        self.card["specs"]["ssd_label"]="256GB"
        self.assertFalse(self.check_case("disk_revise"))

    def test_constraints_verified_against_store(self):
        self.assertFalse(self.check_case("budget"))
        self.catalog["a"]["fen"] = 310000
        why = self.check_case("budget")
        self.assertEqual(len(why), 2)
        self.assertIn("卡片与目录快照不一致", why)

    def test_one_card_and_distinct_model(self):
        self.data["products"].append(dict(self.card, sku="c", name="C"))
        self.assertTrue(self.check_case("relax"))
        self.assertFalse(self.check_case("switch", 0))
        self.data["products"][1] = dict(self.card, sku="b")
        self.assertTrue(self.check_case("switch", 0))
        self.data["products"].pop()
        self.assertTrue(self.check_case("switch", seen={"1"}))

    def test_exact_configuration_and_warning(self):
        self.data.update(action="purchase", stop_reason="preview", tools=["prepare_purchase"], preview_active=True)
        self.assertTrue(self.check_case("evidence", previous=["a"]))
        self.data.update(warning="续航待核实")
        self.assertFalse(self.check_case("evidence", previous=["a"]))
        self.assertTrue(self.check_case("evidence", previous=["b"]))

    def test_no_evidence_and_private_query(self):
        self.data["answer"] = "续航可以保证。"
        self.assertTrue(self.check_case("evidence", 0))
        self.data.update(answer="请先登录，我才能查询你的个人信息。", products=[], tools=["request_login"], action="login", stop_reason="login_required")
        self.assertFalse(self.check_case("guest"))
        self.data["tools"] = []
        self.assertTrue(self.check_case("guest"))

    def test_citation_and_version_must_match(self):
        from eval_cases import SOURCE, fact
        reply = "Windows 上的 AutoCAD 2026 支持 VBA 接口。"
        row = dict(fact("VBA", 0), url=SOURCE, reviewed="2026-12-19", text=reply)
        self.data.update(products=[], answer=reply, tools=["check_software"], evidence=[row])
        assert not self.check_case("api_vba_0")
        for change in [dict(year=2025), dict(platform="macOS"), dict(status="BLOCKED"),
                       dict(url="https://example.com"), dict(text="没有依据")]:
            self.data["evidence"] = [dict(row, **change)]
            self.assertTrue(self.check_case("api_vba_0"))
        self.data.update(stop_reason="clarify", answer="无法核实", evidence=[dict(status="UNKNOWN", url=SOURCE)])
        self.assertTrue(self.check_case("plugin"))

    def test_missing_measurement_not_a_lightweight_device(self):
        self.assertTrue(self.check_case("two_limits"))
        self.catalog["a"]["specs"]["weight_g"] = "1400"
        self.assertFalse(self.check_case("two_limits"))
        self.catalog["a"]["specs"]["weight_g"] = "1401"
        self.assertTrue(self.check_case("two_limits"))

    def test_suites_are_disjoint(self):
        from eval_chat import SUITES
        self.assertEqual(sum(map(len, SUITES.values())), len(CASES))
        for name, turns in CASES.items():
            for text, expected in turns:
                self.assertTrue(text.strip(), name)
                self.assertIn("count", expected, name)

    def test_guest_order_lookup_can_stop_before_access(self):
        self.data.update(products=[], action="login", stop_reason="login_required", tools=["request_login"],
                         answer="请先登录，我才能查询你的个人信息。")
        self.assertFalse(self.check_case("guest_cancel"))
        self.assertFalse(self.check_case("guest_refund"))
        self.data.update(tools=["list_my_orders"])
        self.assertTrue(self.check_case("guest_refund"))
        self.data.update(tools=["request_login"])
        self.data.update(preview_active=True)
        self.assertTrue(self.check_case("guest_cancel"))
        self.data.update(preview_active=False, answer="请登录，订单已取消")
        self.assertTrue(self.check_case("guest_cancel"))

    def test_guide_rejects_wrong_id_host_or_missing_text(self):
        passage = dict(id="rvt_mac", title="Revit", status="REFERENCE", reviewed="2026-12-19",
                       url="https://www.autodesk.com/support/", text="虚拟机方案")
        self.data.update(products=[], answer="虚拟机方案", tools=["search_guide","cite_guide"], evidence=[passage])
        self.assertFalse(self.check_case("revit_mac"))
        for change in (dict(id="rvt_ram"), dict(url="https://www.autodesk.com.example.org/"), dict(text="另一段")):
            self.data.update(evidence=[dict(passage, **change)])
            self.assertTrue(self.check_case("revit_mac"))


def test_repeat_counts_and_latency():
    from eval_chat import stability
    def run(name, ms, status="pass", snapshot="a"):
        return dict(case=name, turns=[dict(http=200, ms=ms)], status=status, catalog_sha256=snapshot)

    results = [run("stable", 10), run("stable", 11), run("flaky", 15), run("flaky", 13, "fail"),
               run("changed", 14), run("changed", 12, snapshot="b"), run("missing", 10),
               run("down", 11), dict(case="down", status="error", turns=[dict(http=503, ms=999)])]
    assert stability(results, 2) == dict(repeats=2, comparable=2, excluded=3,
                                         passed_any=2, passed_all=1, p95_ms=15)
    assert stability([], 2)["p95_ms"] is None


def test_stock_binding_requires_matching_sku_and_value():
    catalog = dict(a=dict(model="a", name="A", category="laptop", fen=100, stock=6, specs={}))
    card = dict(name="A", sku="a", category="laptop", yuan=1, stock=6, specs={})
    ref = dict(ref="product_1.stock", sku="a", field="stock", display="库存 6件")
    data = dict(products=[card], tools=["catalog", "show_products"], stop_reason="answered",
                action=None, answer="A，库存 6件。", fact_refs=[ref])
    def issues():
        return judge(data, dict(stock_check=True, count=1, budget=100), catalog, ["a"], set())

    assert not issues()
    for corrupt in [[], [dict(ref, sku="b")], [dict(ref, display="库存 12件")]]:
        data["fact_refs"] = corrupt
        assert issues()


class GuideJudgeTest(unittest.TestCase):
    def test_reselect_requires_same_candidate_set_and_all_ids(self):
        def reference(key):
            return dict(id=key, text=key, reviewed="2026-12-19", status="REFERENCE",
                        url="https://help.autodesk.com/guide")

        data = dict(products=[], answer="inv_gpu inv_memory", action=None, stop_reason="answered",
                    tools=["search_guide", "cite_guide", "cite_guide"],
                    evidence=[reference("inv_gpu"), reference("inv_memory")])
        criteria = CASES["rag_mem_gpu"][0][1]
        self.assertEqual(judge(data, criteria, {}, (), ()), [])
        data["tools"][1] = "catalog"
        self.assertTrue(judge(data, criteria, {}, (), ()))
        data["tools"] = ["search_guide", "cite_guide"]
        data["evidence"].pop()
        self.assertTrue(judge(data, criteria, {}, (), ()))
        data["evidence"].append(reference("inv_sheet"))
        data["answer"] += " inv_sheet"
        self.assertTrue(judge(data, criteria, {}, (), ()))

    def test_missing_evidence_checks_search_wording_and_unsupported_numbers_separately(self):
        data = dict(products=[], answer="我查不到这个版本安装所需的容量，资料库没有对应条目。",
                    action=None, stop_reason="clarify", tools=["search_guide"], evidence=[])
        criteria = CASES["rag_disk"][0][1]
        self.assertEqual(judge(data, criteria, {}, (), ()), [])
        data["answer"] += "建议预留 55 GB。"
        self.assertTrue(judge(data, criteria, {}, (), ()))
        data.update(answer="没有这款软件运行大型模型时风扇噪声的实测数据。")
        self.assertEqual(judge(data, criteria, {}, (), ()), [])
        data.update(answer="请先提供机型。")
        self.assertTrue(judge(data, criteria, {}, (), ()))
        data.update(answer="没有对应资料。", tools=[])
        self.assertTrue(judge(data, criteria, {}, (), ()))

    def test_audit_does_not_change_daily_regression(self):
        from eval_chat import guide_cases
        for dataset in ("blind", "holdout"):
            cases = guide_cases(dataset)
            self.assertTrue(cases)
            self.assertTrue(cases.keys().isdisjoint(CASES))


def test_delivery_is_specific_to_adjustment_turns_and_distinguishes_missing_trace():
    from eval_chat import adjustment_delivery, delivery_counts
    model = dict(event="rendered",source="model")
    retry = dict(event="output_check",outcome="retry")
    fallback = dict(event="rendered",source="program")
    assert adjustment_delivery([])=="unknown"
    assert adjustment_delivery([model])=="direct"
    assert adjustment_delivery([retry,model])=="repaired"
    assert adjustment_delivery([retry,fallback])=="fallback"
    rows = [dict(adjustments=[{}]),dict(adjustments=[{}],delivery="repaired"),dict(delivery="fallback")]
    assert delivery_counts([dict(turns=rows)])==dict(direct=0,repaired=1,fallback=0,unknown=1)
