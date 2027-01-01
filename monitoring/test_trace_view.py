"""独立运行 python3 -m unittest discover -s monitoring。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from trace_view import recent


class TraceTest(unittest.TestCase):
    def test_filter_and_group(self):
        a, b = "a"*32, "b"*32
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"log"
            self.assertEqual(recent(path), [])
            records = [
                dict(trace_id=a, event="chat_started", question="private"),
                dict(trace_id=b, event="chat_started"),
                dict(trace_id=a, event="store_request", status=200, payload="private"),
                dict(trace_id=b, event="model_reply", kind="text"),
                dict(trace_id=a, event="software_checked", verdict="BLOCKED", cited=True, feature="private"),
                dict(trace_id=a, event="unexpected", reason="private"),
                dict(trace_id="c"*32, event="salegent_request_seconds", endpoint="identity"),
            ]
            path.write_text("".join("prefix "+json.dumps(r)+"\n" for r in records)+'{"trace_id":')
            result = recent(path)
            self.assertEqual([r["id"] for r in result], [b, a])
            self.assertEqual(result[1]["steps"], [{"event":"chat_started"}, {"event":"store_request","status":200},
                                                  {"event":"software_checked","verdict":"BLOCKED","cited":True}])
            self.assertNotIn("private", json.dumps(result))

    def test_stream_timing_without_draft_or_tool_parameters(self):
        with TemporaryDirectory() as tmp:
            file = Path(tmp)/"log"
            records = [dict(event="chat_started"),dict(event="model_first_text", elapsed_ms=10),
                       dict(event="stream_latency", stage="feedback", elapsed_ms=23)]
            file.write_text("".join(json.dumps(dict(row, trace_id="a"*32, text="private", arguments="private"))
                                    + "\n" for row in records))
            self.assertEqual(recent(file)[0]["steps"], records)

    def test_read_batch_only_discloses_operational_metadata(self):
        key = "e"*32
        records = [
            dict(event="chat_started"),
            dict(event="salegent_account_read_seconds", part="delivery", outcome="success", elapsed_ms=3),
            dict(event="read_batch", count=3, failed=1, parallel=True),
            dict(event="read_checkpoint", count=1),
            dict(event="read_resumed", count=1, pending=2),
            dict(event="read_resume_result", count=1, remaining=1, outcome="remaining"),
            dict(event="output_check", stage="arguments", round=2, reason="invalid_args", outcome="retry", remaining=2),
            dict(event="repair_result", count=1, round=3, reason="answered", outcome="accepted"),
            dict(event="token_budget", outcome="blocked", spent=4096, reserved=2048, limit=5000),
        ]
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"trace"
            path.write_text("".join(json.dumps(dict(r, trace_id=key, order_id="secret", data="private"))+"\n"
                                    for r in records))
            self.assertEqual(recent(path), [dict(id=key, steps=records)])

    def test_skill_trace_excludes_instructions_and_input(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"trace"
            steps = [dict(event="chat_started"), dict(event="skill_loaded", skill="after-sales", source="model"),
                     dict(event="skill_unavailable", skill="order-tracking", source="tool")]
            path.write_text("".join(json.dumps(dict(r, trace_id="b"*32, body="secret", question="private"))+"\n"
                                    for r in steps))
            self.assertEqual(recent(path)[0]["steps"], steps)

    def test_plan_trace_has_counts_only(self):
        key = "d"*32
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"log"
            report = dict(event="plan_memory", operation="apply", outcome="applied", inherited=3, changed=1, removed=1)
            path.write_text(json.dumps(dict(event="chat_started", trace_id=key))+"\n"+
                            json.dumps(dict(report, trace_id=key, version="secret", owner="private", budget=7000)))
            self.assertEqual(recent(path)[0]["steps"][-1], report)

    def test_guide_trace_never_contains_text_or_raw_queries(self):
        key = "b"*32
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"log"
            steps = [dict(event="chat_started"),dict(event="guide_batch",retry=True,groups=1,reads=3,added=0,tokens=600),
                     dict(event="guide_coverage",groups=2,covered=1,gaps=1,reads=3,more=False),
                     dict(event="guide_search",part=2,retry=True,mode="hybrid",pool=6,
                     candidates=3,topics=2,reordered=True,before_coverage=1,coverage=2),dict(event="guide_cited",cited=0,reason="missing_topic")]
            path.write_text("".join(json.dumps(dict(r,trace_id=key,query="private", text="private"))+"\n" for r in steps))
            self.assertEqual(recent(path)[0]["steps"],steps)
