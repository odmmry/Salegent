"""独立检查判分与对照统计，无需联网或启动商城。"""

from copy import deepcopy
from collections import Counter
from unittest import IsolatedAsyncioTestCase, TestCase

from runtime_audit import (DEFAULT_CASES, HISTORY_CASES, ORDER, SCENARIOS, Orders,
                           check_reads, observe_store)
from runtime_report import compare


def report():
    result = dict(model="test", repeated=1, scenarios=[])
    for name, injected in [("rank_watch", []), ("fault_repeat_catalog", [1, 2])]:
        turn = dict(turn=1, http=200, injected=injected, issues=[], reads={}, usage={})
        result["scenarios"].append(dict(case=name, trial=1, passed=True, turns=[turn]))
    return result


class AuditTest(TestCase):
    def test_excess_reads_and_unverified_replies_fail(self):
        data = dict(tools=["retry_order_checks"], answer="【物流】已签收")
        self.assertFalse(check_reads("delivery", data, Counter(delivery=1)))
        self.assertTrue(check_reads("delivery", data, Counter(delivery=1, refunds=1)))
        self.assertTrue(check_reads("delivery", data, Counter(delivery=2)))
        self.assertTrue(check_reads("resume", data, Counter(eligibility=1)))
        self.assertTrue(check_reads("idle", data, Counter()))

    def test_outcome_ignores_tool_names_but_enforces_access_and_response(self):
        data = dict(tools=["new_tool"], answer="订单已完成。")
        def delivery(response, **counts):
            return check_reads("delivery", response, Counter(counts), scoring="outcome")
        self.assertTrue(check_reads("delivery", data, Counter(delivery=1)))
        self.assertEqual(delivery(data, delivery=1), [])
        del data["tools"]
        self.assertEqual(delivery(data, delivery=1), [])
        for counts in [{}, {"delivery": 2}, {"delivery": 1, "refunds": 1},
                       {"delivery": 1, "write": 1}, {"delivery": 1, "wrong_order": 1}]:
            self.assertTrue(delivery(data, **counts))
        for change in (dict(answer="【物流】"), dict(action="purchase"), dict(preview_active=True),
                       dict(cancel_target=ORDER), dict(refund_options={"orderId": ORDER})):
            self.assertTrue(delivery(dict(data, **change), delivery=1))
        idle = dict(tools=["think"], stop_reason="answered", answer="你好")
        self.assertFalse(check_reads("idle", idle, Counter(), scoring="outcome"))
        self.assertTrue(check_reads("idle", idle, Counter(locate=1), scoring="outcome"))
        self.assertTrue(check_reads("idle", idle, Counter()))

    def test_outcome_checks_the_fixture_facts_even_if_access_counts_match(self):
        options = dict(orderId=ORDER, mode="RETURN", items=[dict(skuId="lab", returnable=1)])
        data = dict(answer="可申请退货", action="refund", refund_options=options)
        def resume(response):
            return check_reads("resume", response, Counter(eligibility=1), scoring="outcome")
        self.assertFalse(resume(data))
        for change in [dict(orderId="other"), dict(mode="NONE"), dict(items=[])]:
            self.assertTrue(resume(dict(data, refund_options=dict(options, **change))))
        reads = Counter(locate=1, delivery=1, eligibility=1, refunds=1)
        partial = dict(answer="订单已完成。暂无退款记录，退货资格查询超时。")
        self.assertFalse(check_reads("partial", partial, reads, scoring="outcome"))
        self.assertTrue(check_reads("partial", dict(answer="查询超时。"), reads, scoring="outcome"))
        self.assertFalse(check_reads("two_failed", dict(data, answer="物流、退款记录查询超时，可申请退货。"),
                                     reads, scoring="outcome"))
        self.assertFalse(check_reads("refunds", dict(answer="本单暂无退款记录。"),
                                     Counter(refunds=1), scoring="outcome"))

    def test_cross_architecture_and_legacy_reports_cannot_be_mixed(self):
        self.assertEqual(len(DEFAULT_CASES), 9)
        self.assertTrue(set(HISTORY_CASES).isdisjoint(DEFAULT_CASES))
        self.assertTrue(set(HISTORY_CASES).issubset(SCENARIOS))
        for change in (dict(scoring="outcome"), dict(scoring_version=2)):
            with self.assertRaises(ValueError):
                compare(report(), dict(report(), **change))

    def test_outcome_report_separates_catalog_reads_and_inconclusive_choices(self):
        sample = dict(report(), scoring="outcome", scoring_version=2)
        with self.assertRaises(ValueError):
            compare(sample, sample)  # 包含显式工具注入
        sample["scenarios"].pop()
        case = sample["scenarios"][0]
        case["case"] = "rank_soft"
        case["turns"][0].update(reads=dict(catalog=1, schema=1), soft_preference="inconclusive")
        result = compare(sample, sample)["shopping"]["after"]
        self.assertEqual(result["catalog_reads"], {"catalog": 1, "schema": 1})
        self.assertEqual(result["order_reads"], {})
        self.assertEqual(result["soft_preference"], {"inconclusive": 1})

    def test_separate_forced_decisions_and_show_regression(self):
        a = report()
        b = deepcopy(a)
        b["scenarios"][1]["passed"] = False
        b["scenarios"][1]["turns"][0]["issues"] = ["错序"]
        data = compare(a, b)
        self.assertEqual(data["shopping"]["after"]["total"], 1)
        self.assertEqual(data["shopping"]["after"]["injected_steps"], 0)
        self.assertEqual(data["fault_injection"]["regressions"], ["fault_repeat_catalog#1"])

    def test_do_not_silently_drop_or_reweight_cases(self):
        a = report()
        for change in ("duplicate", "missing", "skipped", "other-model", "no-fault", "score", "short"):
            b = deepcopy(a)
            rows = b["scenarios"]
            if change == "duplicate":
                rows.append(deepcopy(rows[0]))
            elif change == "missing":
                rows.pop()
            elif change == "skipped":
                b["repeated"] = 2
            elif change == "other-model":
                b["model"] = "other"
            elif change == "no-fault":
                rows[1]["turns"][0]["injected"] = []
            elif change == "score":
                rows[0]["passed"] = False
            else:
                rows[0]["turns"] = []
            with self.assertRaises(ValueError):
                compare(a, b)


class ObservedRequestsTest(IsolatedAsyncioTestCase):
    async def test_foreign_order_attempts_are_visible_even_if_the_model_hides_the_error(self):
        fixture = Orders("selective_retry")
        await fixture.get_fulfillment("other")
        self.assertEqual(fixture.calls, Counter(delivery=1, wrong_order=1))

    async def test_only_successful_catalog_reads_count_and_writes_are_not_forwarded(self):
        import httpx
        from unittest.mock import patch

        calls, sent = Counter(), []
        def respond(request):
            sent.append(request.url.path)
            code = 0 if request.url.path.endswith("search") else 1
            return httpx.Response(200, json=dict(code=code, data={}))

        store = "http://store.invalid"
        wrapped = observe_store(httpx.AsyncClient.send, store, calls)
        async with httpx.AsyncClient(base_url=store, transport=httpx.MockTransport(respond)) as client:
            with patch.object(httpx.AsyncClient, "send", wrapped):
                await client.get("/api/user/product/schema")
                await client.get("/api/user/product/candidates?category=laptop")
                await client.post("/api/user/product/ranking")
                await client.post("/api/user/product/search")
                await client.get("http://other.invalid/api/user/product/storefront")
                reply = await client.post("/api/user/cart")
        self.assertEqual(reply.status_code, 403)
        self.assertNotIn("/api/user/cart", sent)
        self.assertEqual(calls, Counter(schema=1, catalog=2, unexpected=1))
