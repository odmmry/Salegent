"""使用归档结果离线验证统计与盲评，禁止缺组或错用旧评语。"""
import json
from pathlib import Path

import pytest
from eval_skills import evidence_keys
from skills_report import blind, read_rows, summary, correct_tool_route

DATA = Path(__file__).resolve().parents[2] / "docs/experiments/skills/four-way"


def test_archived_summary_and_blind_inputs():
    rows = read_rows(DATA / "turns.jsonl")
    notes = json.loads((DATA / "reviews.json").read_text())
    assert summary(rows, notes) == json.loads((DATA / "summary.json").read_text())
    review = list(blind(rows))
    assert len(review) == 16
    assert all(set(r) == {"id","question","prior","answer","evidence"} for r in review)
    with pytest.raises(ValueError, match="评语"):
        summary(rows, {})


def test_incomplete_or_duplicate_runs_rejected(tmp_path):
    data = (DATA / "turns.jsonl").read_text().splitlines()
    p = tmp_path / "incomplete.jsonl"
    for rows in (data[:-1], data[:-1]+[data[0]]):
        p.write_text("\n".join(rows))
        with pytest.raises(ValueError, match="完整"):
            read_rows(p)


def test_both_evidence_formats_are_recorded():
    assert evidence_keys({"evidence":[{"id":"inv_storage"}, {"status":"BLOCKED"}]}) == ["inv_storage","status:BLOCKED"]


def test_no_call_cannot_pass_a_required_read():
    assert not correct_tool_route(dict(case="payment", turn=1, tools=[]))
    assert correct_tool_route(dict(case="payment", turn=1, tools=["query_payment_status"]))
