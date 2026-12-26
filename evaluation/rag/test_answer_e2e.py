"""离线检查规格回答、引用一致性和抽样边界，不需要访问模型。"""
import unittest
from unittest.mock import AsyncMock, patch

import eval_answer_e2e as e


class Answers(unittest.TestCase):
    keys = ["disk", "other", "ram"]
    chunks = {"disk":["商品甲","存储","30 GB"], "other":["商品乙","内存","8 GB"],
              "ram":["商品甲","内存","8 GB"]}
    gold = ["disk","ram"]
    disk = {"field":"存储","value":"30 GB","ref":1}
    ram = {"field":"内存","value":"8 GB","ref":3}

    def grade(self,*items):
        return e.grade(list(items),self.keys,self.gold,self.chunks)

    def test_match_requires_correct_source_and_value(self):
        self.assertTrue(self.grade(self.disk,self.ram)["strict"])
        swapped = self.grade(dict(self.disk,ref=3),dict(self.ram,ref=1))
        self.assertTrue(swapped["correct"] and swapped["cited"])
        self.assertFalse(swapped["strict"])
        other = self.grade(self.disk,dict(self.ram,ref=2))
        self.assertTrue(other["correct"])
        self.assertFalse(other["strict"])
        self.assertEqual((other["supported"],other["grounded"]),(2,1))
        wrong = self.grade(self.disk,dict(self.ram,value="16 GB"))
        self.assertEqual(wrong["supported"],1)
        self.assertTrue(wrong["cited"])
        self.assertFalse(wrong["correct"])

    def test_incomplete_and_invalid(self):
        self.assertEqual(self.grade(self.ram)["coverage"],.5)
        self.assertFalse(self.grade()["strict"])
        for v in (True,-1,4,0,1):
            with self.assertRaises(ValueError):
                self.grade(self.disk,dict(self.ram,ref=v))

    def test_rank_and_select(self):
        self.assertEqual(e.selected("select",{"ids":[3,1]},self.keys),["ram","disk"])
        for stage,ids in (("select",[1,1]),("select",[1,2,3]),("rank",[1]),("select",["2"])):
            with self.assertRaises(ValueError):
                e.selected(stage,{"ids":ids},self.keys)
        self.assertEqual(e.selected("select",{"ids":[]},self.keys),[])

    def test_no_labels_or_source_ids_in_model_input(self):
        q = e.payload("answer","问",self.keys,self.chunks)["messages"][1]["content"]
        self.assertNotIn("gold",q)
        for k in self.keys:
            self.assertNotIn(k,q)


class Stages(unittest.IsolatedAsyncioTestCase):
    async def test_e_renumbers_and_sums_both_calls(self):
        calls = [dict(text=t,ms=20,prompt=30,completion=12,finish="stop") for t in
                 ('{"ids":[3]}','{"items":[{"field":"内存","value":"8 GB","ref":1}]}')]
        calls[0]["stage"], calls[1]["stage"] = "select", "answer"
        case = dict(id="t",question="内存",gold=["ram"],methods={"topic":{"top":Answers.keys}})
        with patch.object(e,"request",AsyncMock(side_effect=calls)) as mock:
            row = await e.trial(None,case,"E",Answers.chunks)
        self.assertTrue(row["strict"])
        self.assertEqual((row["tokens"],row["ms"]),(84,40))
        self.assertNotIn("商品乙",mock.call_args.args[-1]["messages"][1]["content"])

    async def test_invalid_selection_never_sees_hidden_candidates(self):
        row = dict(text='{"ids":[42]}',stage="select",ms=10,prompt=10,completion=3,finish="stop")
        case = dict(id="t",question="内存",gold=["ram"],methods={"topic":{"top":Answers.keys}})
        with patch.object(e,"request",AsyncMock(return_value=row)) as mock:
            result = await e.trial(None,case,"E",Answers.chunks)
        self.assertEqual(mock.call_count,1)
        self.assertTrue(result["invalid"])
        self.assertFalse(result["strict"] or result["available"])


class PairReport(unittest.TestCase):
    def test_equal_totals_can_hide_opposite_changes(self):
        cases = [dict(id="x",gold=["cpu"]),dict(id="y",gold=["ram","os"])]
        rows = []
        for case in cases:
            for arm in e.ARMS:
                ok = (case["id"]=="x") == (arm=="A")
                rows.append(dict(id=case["id"],arm=arm,ms=1,strict=ok,
                                 correct=ok,cited=ok,available=ok,invalid=False,
                                 claims=1,supported=1,grounded=1,calls=1,prompt=3,completion=1,
                                 tokens=4,coverage=int(ok)))
        r = e.analyze(cases,rows)
        self.assertEqual(r["pairs"]["A->D"],{"gained":["y"],"lost":["x"]})
        self.assertEqual(r["summary"]["D"]["strict_2"],1)
        with self.assertRaises(ValueError):
            e.analyze(cases,rows[:-1])

    def test_sampling_uses_equal_strata(self):
        if not (e.INPUT / "ranks.jsonl").exists():
            self.skipTest("未生成离线候选文件")
        _, samples = e.dataset(48)
        self.assertEqual(len({r["id"] for r in samples}),48)
        self.assertEqual(e.Counter((r["group"],len(r["gold"])) for r in samples),
                         {(g,n):12 for g in ("original","extra") for n in (1,2)})
        for r in samples:
            self.assertEqual(len(set(r["pool"])),100)
            self.assertTrue(set(r["gold"]).issubset(r["pool"]))
