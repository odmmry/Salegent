"""候选窗口只由问题和可见片段决定，测试不需要网络或模型。"""
import unittest

from eval_guide_window import decide, Focus, summary


class WindowPolicyTest(unittest.TestCase):
    def setUp(self):
        self.pool = ["inv_storage", "inv_cpu", "inv_gpu", "inv_memory", "inv_sheet"]

    def check(self,q,expected,pool=None):
        self.assertEqual(decide(q,Focus.from_question(q),pool or self.pool),expected)

    def test_multiple_topics_can_be_covered_by_three(self):
        self.check("处理器主频与硬盘空间有什么要求？", "covered")
        self.check("处理器和内存有要求吗？", "missing_topic")

    def test_unknown_or_unresolved_is_not_treated_as_simple(self):
        self.check("做一个大装配，要配多大才够？", "unclear")
        self.check("CPU 怎么选？另外要买授权不？", "extra_question")
        self.check("硬盘要多大，另外机房能用吗？", "unclear")

    def test_no_benefit_from_expanding_a_small_pool(self):
        self.check("内存和显卡呢？", "small_pool", self.pool[:3])

    def test_no_answer_does_not_inflate_recall(self):
        def row(gold,selected,accepted):
            choice=dict(keys=self.pool[:3],selected=selected,accepted=accepted,input_tokens=7)
            return dict(choices={"x":choice},routes={"original":choice["keys"]},gold=gold,reason="covered")
        rows=[row(self.pool[:2],self.pool[:2],self.pool[:1]),row([],[],[]),row([],None,None)]
        result=summary(rows)
        self.assertEqual(result["positives"],1)
        self.assertEqual(result["windows"]["x"],dict(expanded=0,covered=1,selected=1,accepted=0,
                                                       abstain=1,no_candidates=0,wrong_evidence=0,lost_at_check=1,
                                                       input_tokens=21))
