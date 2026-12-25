import json
from pathlib import Path
import tempfile
import unittest
from release_report import aggregate, CASES, usage


class ReleaseReportTest(unittest.TestCase):
    def report(self):
        rows = [dict(case=name, status="pass", trial=1, catalog_sha256="unchanged",
                     turns=[dict(question=q,expected=rules,http=200,ms=100,issues=[]) for q,rules in turns])
                for name,turns in CASES.items()]
        return dict(started="test",results=rows,stability=dict(repeats=1))

    def test_usage_tracks_missing_and_legacy_cache_fields(self):
        turns = [{"trace":"#one"}, {"trace":"#two"}, {}]
        def event(tid, **counts):
            return json.dumps(dict(event="salegent_llm_seconds", trace_id=tid, **counts))
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "log"
            self.assertIsNone(usage(turns, log)["input_tokens"])
            log.write_text("\n".join([
                event("one", input_tokens=100, output_tokens=10, cached_input_tokens=80),
                event("other", input_tokens=9999, output_tokens=2),
                event("one", input_tokens=30, output_tokens=20),
                event("two", input_tokens=40, output_tokens=5, cached_input_tokens=41),
                event("two", input_tokens=0), "{salegent_llm_seconds"
            ]))
            data = usage(turns, log)
            self.assertEqual((data["turns_with_usage"], data["measured_turns"]), (2,3))
            self.assertEqual((data["calls_with_usage"], data["events_without_usage"]), (3,1))
            self.assertEqual((data["input_tokens"], data["output_tokens"]), (170,35))
            self.assertEqual((data["cached_input_tokens"], data["uncached_input_tokens"],
                              data["unclassified_input_tokens"]), (80,20,70))

    def test_reject_missing_case(self):
        data=self.report()
        data["results"].pop()
        with self.assertRaises(ValueError):
            aggregate(data)

    def test_reject_unchecked_turn(self):
        data=self.report()
        data["results"][0]["turns"][0]["expected"]={}
        with self.assertRaises(ValueError):
            aggregate(data)

    def test_count_failed_calls(self):
        data=self.report()
        data["results"][0].update(status="error",turns=[])
        result=aggregate(data)
        self.assertEqual(result["stability"]["excluded"],1)
        self.assertEqual(result["totals"]["error"],1)
        self.assertEqual(len(result["failures"]),1)

    def test_empty_report_cannot_pass(self):
        data = self.report()
        data.update(results=[], stability={"repeats": 0})
        with self.assertRaises(ValueError):
            aggregate(data)

    def test_require_judgment_and_snapshot(self):
        for field in ("issues", "catalog_sha256"):
            with self.subTest(field=field):
                data = self.report()
                first = data["results"][0]
                target = first if field == "catalog_sha256" else first["turns"][0]
                target.pop(field)
                with self.assertRaises(ValueError):
                    aggregate(data)
