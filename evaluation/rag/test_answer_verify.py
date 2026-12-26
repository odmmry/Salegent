"""复核实验的证据隔离、评分与正控。无须模型密钥。"""
import json
import unittest

import eval_answer_verify as v
import eval_verify_faults as faults


class VerificationTest(unittest.TestCase):
    chunks = {"a":["甲","Linux","最低","内存","8 GB"],
              "b":["甲","Windows","推荐","内存","16 GB"],
              "c":["甲","Linux","最低","硬盘","40 GB"]}
    keys = ["a","b","c"]
    answer = [{"field":"内存","value":"8 GB","ref":1},{"field":"硬盘","value":"40 GB","ref":3}]

    def result(self, original, action, keys=None, **data):
        keys = self.keys if keys is None else keys
        reply = dict(finish="stop",prompt=10,completion=8,ms=7,
                     text=json.dumps(dict(action=action,missing=False,**data)))
        old = dict(id="t",arm="D",gold=["a","c"],strict=original==self.answer,
                   available=len(keys)>0,claims=len(original),grounded=len(original),tokens=5)
        return v.evaluate(reply,original,keys,old,self.chunks)

    def test_only_the_visible_evidence_is_forwarded(self):
        body = v.verification_payload("需要多少内存",["a"],self.chunks,"{}")
        self.assertEqual([m["role"] for m in body["messages"]],["system","user"])
        prompt = body["messages"][1]["content"]
        self.assertIn("Linux",prompt)
        self.assertNotIn("Windows",prompt)
        self.assertNotIn("gold",prompt)

    def test_preserve_fix_and_regress(self):
        keep = self.result(self.answer,"keep")
        fixed = self.result(self.answer[:1],"revise",items=self.answer)
        lost = self.result(self.answer,"revise",items=self.answer[:1])
        result = v.summarize([keep,fixed,lost])
        self.assertEqual((result["corrected"],result["regressed"],result["changed"]),(1,1,2))
        self.assertEqual(result["tokens"],54)

    def test_nonexistent_reference_cannot_pass(self):
        bad = self.result(self.answer[:1],"keep",keys=[])
        self.assertTrue(bad["invalid"] and bad["unsafe_after"])
        self.assertFalse(bad["after"])
        self.assertTrue(self.result(self.answer,"revise")["invalid"])

    def test_faults_leave_original_intact(self):
        original = json.dumps(self.answer)
        for kind in faults.KINDS:
            edited = faults.corrupt(kind,self.answer,self.keys,self.chunks)
            self.assertNotEqual(edited,self.answer)
            self.assertFalse(self.result(edited,"keep")["after"])
            self.assertEqual(json.dumps(self.answer),original)


class PromptIsolation(unittest.TestCase):
    def test_default_includes_independent_role_and_explicit_empty_evidence(self):
        body = v.verification_payload("问题",[],{},'{"items":[]}')
        system,user = [m["content"] for m in body["messages"]]
        self.assertIn("独立的资料核查员",system)
        self.assertNotIn("商品配置顾问",system)
        self.assertIn("资料数量：0\n可用资料：[]",user)
        self.assertIn("资料数量：0\n可用资料：[]",
                      v.base.payload("answer","问题",[],{})["messages"][1]["content"])

    def test_each_ablation_changes_only_one_message(self):
        from eval_verifier_ablation import variants
        arms = variants("问题",[],{},'{"items":[]}')
        for left,right,same in [("legacy","count",0),("legacy","prompt",1),
                                ("count","both",1),("prompt","both",0)]:
            a,b = arms[left]["messages"],arms[right]["messages"]
            self.assertEqual(a[same],b[same])
            self.assertNotEqual(a[1-same],b[1-same])
        self.assertEqual(arms["both"],v.verification_payload("问题",[],{},'{"items":[]}'))

    def test_count_is_scoped_to_visible_keys(self):
        prompt = v.verification_payload("问题",["a"],VerificationTest.chunks,"{}")["messages"][1]["content"]
        self.assertIn("资料数量：1",prompt)
        self.assertNotIn("Windows",prompt)
