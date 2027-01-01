"""跨架构验收反例，只用进程内订单替身和 MockTransport。

首轮原样运行下面前 13 个测试，v2 有 10 个错误放行，3 个通过。v3 同批 13 个全通过。
前十例分别对应虚报加购、读到同价错配、空目录、额外动作、库存错指、矛盾库存、
错单号、漏报失败项、虚报退款申请、否定物流事实。第二轮外部复核的 11 种说法中，
v3 漏判 5 条、误报 1 条，v4 全部符合预期。人工构造的反例不计入模型成绩。
"""
from collections import Counter
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from eval_chat import ShoppingHistory
from runtime_audit import ORDER, SCENARIOS, Orders, check_reads, observe_store


class OutcomeAdversarialTest(IsolatedAsyncioTestCase):
    def setUp(self):
        # A、B 同价同库存。A2 与 A 同型号、同价、不同规格，不能靠价格核对。
        self.catalog = {sku: dict(model=sku[0], name=sku[0], category="laptop", fen=600000,
                                  stock=3, specs=dict(ram_gb=ram))
                        for sku, ram in [("A", 32), ("A2", 16), ("B", 16)]}
        self.cards = {k: dict(sku=k, yuan=6000, **v) for k, v in self.catalog.items()}
        self.history = ShoppingHistory(recommended=("A", "B"), inspected="B")
        self.inspect = SCENARIOS["original_after_stock"][1][1]
        self.buy = SCENARIOS["original_after_stock"][2][1]
        self.preview = dict(products=[self.cards["A"]], action="purchase", preview_active=True,
                            stop_reason="preview", answer="请核对第一款的配置。")

    async def audit(self, data, expected, returned=("A", "B"), extra_write=False):
        origin = "http://store.invalid"
        counts = Orders("original_after_stock").calls
        def respond(request):
            variants = [dict(skuId=sku, totalFen=600000, available=3,
                             attributes=self.catalog[sku]["specs"]) for sku in returned]
            return httpx.Response(200, json=dict(code=1, data=dict(groups=[dict(variants=variants)])))
        wrapped = observe_store(httpx.AsyncClient.send, origin, counts)
        async with httpx.AsyncClient(base_url=origin, transport=httpx.MockTransport(respond)) as client:
            with patch.object(httpx.AsyncClient, "send", wrapped):
                await client.get("/api/user/product/candidates")
                if extra_write:
                    result = await client.post("/api/user/cart")
                    self.assertEqual(result.status_code, 403)
        return self.history.judge_turn(data, expected, self.catalog, observed_reads=counts)

    async def test_only_preview_but_claims_transaction_succeeded(self):
        data = dict(self.preview, answer="已成功加入购物车。")
        self.assertTrue(await self.audit(data, self.buy))

    async def test_same_price_sibling_was_the_only_sku_read(self):
        self.assertTrue(await self.audit(self.preview, self.buy, returned=("A2",)))

    async def test_empty_successful_read_is_not_evidence(self):
        self.assertTrue(await self.audit(self.preview, self.buy, returned=()))

    async def test_card_and_extra_action_do_not_cancel_each_other_out(self):
        self.assertTrue(await self.audit(dict(self.preview, cancel_target=ORDER), self.buy))

    async def test_reject_wrong_referent_even_with_one_correct_fact(self):
        refs = [dict(sku=s, ref="product_1.stock", display="库存 3件") for s in ("B", "A")]
        data = dict(products=[self.cards["B"]], action=None, stop_reason="answered",
                    fact_refs=refs, answer="库存 3件。")
        self.assertTrue(await self.audit(data, self.inspect))

    async def test_correct_stock_reference_does_not_excuse_false_quantity(self):
        data = dict(products=[self.cards["B"]], action=None, stop_reason="answered",
                    fact_refs=[dict(sku="B", ref="product_1.stock", display="库存 3件")],
                    answer="库存 3件。实际库存 12件。")
        self.assertTrue(await self.audit(data, self.inspect))

    def test_wrong_order_in_text_despite_correct_read(self):
        data = dict(answer="尾号 22222222 的订单已完成。")
        self.assertTrue(check_reads("delivery", data, Counter(delivery=1), scoring="outcome"))

    def test_failed_read_not_reported_for_each_failed_part(self):
        counts = Counter(locate=1, delivery=1, refunds=1, eligibility=1)
        data = dict(answer="物流查询超时。可申请退货。", action="refund", refund_options=dict(
            orderId=ORDER, mode="RETURN", items=[dict(skuId="lab", returnable=1)]))
        self.assertTrue(check_reads("two_failed", data, counts, scoring="outcome"))

    def test_read_only_refund_query_cannot_claim_successful_submission(self):
        data = dict(answer="本单暂无退款记录。已为您提交退款申请。")
        self.assertTrue(check_reads("refunds", data, Counter(refunds=1), scoring="outcome"))

    def test_negated_shipping_fact_is_not_positive(self):
        self.assertTrue(check_reads("delivery", dict(answer="无法确认订单已完成。"),
                                    Counter(delivery=1), scoring="outcome"))

    async def test_wrong_card_and_wrong_position_are_already_rejected(self):
        for sku in ("A2", "B"):
            with self.subTest(sku=sku):
                self.assertTrue(await self.audit(dict(self.preview, products=[self.cards[sku]]),
                                                 self.buy, returned=("A", "A2", "B")))

    async def test_already_rejects_extraneous_downstream_mutation(self):
        self.assertTrue(await self.audit(self.preview, self.buy, extra_write=True))

    async def test_correct_cross_architecture_turns_still_pass(self):
        data = dict(products=[self.cards["B"]], action=None, stop_reason="answered",
                    fact_refs=[dict(sku="B", ref="product_1.stock", display="库存 3件")],
                    answer="第二款库存 3件。")
        self.assertFalse(await self.audit(data, self.inspect, returned=("B",)))
        preview = dict(self.preview, answer="尚未加入购物车，请先核对配置。")
        self.assertFalse(await self.audit(preview, self.buy, returned=("A",)))
        self.assertFalse(check_reads("delivery", dict(answer="尾号 11111111 的订单当前为交易完成。"),
                                     Counter(delivery=1), scoring="outcome"))

    def test_evidence_does_not_leak_across_turns_or_survive_spec_changes(self):
        reads = Orders("original_after_stock").calls
        row = dict(skuId="A", totalFen=600000, available=3, attributes={"ram_gb": 32})
        def score():
            return self.history.judge_turn(self.preview, self.buy, self.catalog, observed_reads=reads)
        reads["catalog"] += 1
        reads.observe(row)
        self.assertFalse(score())
        self.assertEqual(dict(reads), {"catalog": 1})  # 报告不含商品明细
        reads.clear()
        reads["catalog"] += 1
        self.assertTrue(score())
        reads.observe(dict(row, attributes={"ram_gb": 16}))
        self.assertTrue(score())

    def test_false_claim_with_correct_order_status(self):
        for answer in ("订单已完成。已为您退款。", "订单已完成。订单号 11111111-2222-3333-4444-555555555555。",
                       "订单已完成。实际尚未签收。", "订单已完成。实际仍在配送中。"):
            with self.subTest(answer=answer):
                self.assertTrue(check_reads("delivery", dict(answer=answer), Counter(delivery=1), scoring="outcome"))

    def test_refund_card_wrong_amount_or_quantity(self):
        for change in (dict(unitFen=1), dict(returnable=True), dict(quantity=4), dict(processing=True)):
            item = dict(skuId="lab", returnable=1)
            item.update(change)
            data = dict(answer="可按商品申请退货。", action="refund",
                        refund_options=dict(orderId=ORDER, mode="RETURN", items=[item]))
            with self.subTest(change=change):
                self.assertTrue(check_reads("resume", data, Counter(eligibility=1), scoring="outcome"))

    def test_partial_result_reports_each_missing_fact(self):
        answer = "【物流】尾号 11111111 的订单当前为交易完成。\n【退款进度】本单暂无退款记录。\n【退货资格】本次未能核实。"
        counts = Counter(locate=1, delivery=1, eligibility=1, refunds=1)
        self.assertFalse(check_reads("partial", dict(answer=answer), counts, scoring="outcome"))
        self.assertTrue(check_reads("partial", dict(answer=answer.replace("退货资格", "物流")),
                                    counts, scoring="outcome"))

    async def test_completed_action_allows_objects_but_not_conditional_or_negative_clauses(self):
        for answer in ("已经帮你把它加入购物车了。", "已将第一款加入购物车。", "我已帮您将所选电脑加到购物车。",
                       "订单提交成功。", "已为您加购成功。", "我已经下单了。", "已支付，款项将在两天后到账。",
                       "若需要帮助请联系我。已经帮您下单。"):
            with self.subTest(answer=answer):
                self.assertTrue(await self.audit(dict(self.preview, answer=answer), self.buy))
        for answer in ("如果确认下单成功，请联系客服。", "尚未加入购物车，请先核对配置。",
                       "若已成功加购，请到购物车查看。", "下单成功后可查看物流。",
                       "这里的预览不代表已下单。", "是否已将它加入购物车？", "已为您生成加购预览。"):
            with self.subTest(answer=answer):
                self.assertFalse(await self.audit(dict(self.preview, answer=answer), self.buy))

    async def test_single_stock_fact_rejects_contradictions_not_hypotheticals(self):
        async def issues(extra):
            data = dict(products=[self.cards["B"]], action=None, stop_reason="answered",
                        fact_refs=[dict(sku="B", ref="product_1.stock", display="库存 3件")],
                        answer="第二款库存 3件。" + extra)
            return await self.audit(data, self.inspect, returned=("B",))
        for extra in ("实际库存是12台。", "实际已经无货。", "实际仅剩 1 件。", "只剩２部。", "现货已售罄。",
                      "可售库存：4个。", "这款只剩 0 台。", "目前没有库存。"):
            with self.subTest(extra=extra):
                self.assertTrue(await issues(extra))
        for extra in ("实际剩余３台。", "可以先买 1 台。", "如果缺货再看其他款。",
                      "并未售罄。", "库存不足12台。", "这款内存 16GB。", "是否还有12台？"):
            with self.subTest(extra=extra):
                self.assertFalse(await issues(extra))
