"""使用真实资料清单、离线召回和脚本化模型验证版本、平台与工具边界。"""
from unittest.mock import AsyncMock
from copy import deepcopy
import json

import pytest
from app.rag import retrieval
from app.rag.consult import Consultation, Citation, GuideRequest
from app.rag.guide_index import DATA, GUIDES, PLATFORMS, build_index
from app.rag.guide_scope import mentioned, resolve_scope, versions
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from tests.runtime.test_feedback import call


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setattr(retrieval, "encoder", lambda: None)


@pytest.mark.parametrize("value,expected", [
    ("UE5.6 Mac Xcode 15.2", {"5.6"}),
    ("UE 5.5 和 5.6", {"5.5", "5.6"}),
    ("Unity 6000.0 在 Ubuntu 24.04 上怎么跑", {"6.0"}),
    ("虚幻引擎５.６ 本地 VS 2022", {"5.6"}),
    ("UE 5.6.1", {"5.6.1"}),
    ("Unreal Engine 在 macOS 14.0 上", set()),
    ("Unity 6.1", {"6.1"}),
    ("Inventor2026 2020个零件", {"2026"}),
])
def test_version_is_bound_to_engine(value, expected):
    assert versions(value) == expected
    assert not mentioned("Vue community true")


def test_followup_changes_version_without_using_assistant_or_old_platform():
    history = [dict(role="user", content="Mac 上用 UE 5.5"),
               dict(role="assistant", content="Windows 上的 UE 5.6 呢？")]
    assert resolve_scope("换成 5.6 后呢？", history, "unreal engine") == (
        {"unreal engine"}, {"5.6"}, {"mac"})
    assert resolve_scope("Windows 呢？", history, "unreal engine")[-1] == {"windows"}
    assert resolve_scope("Unity 6.0 的显卡要求呢？", history, "unity")[-1] == set()


@pytest.mark.anyio
@pytest.mark.parametrize("question,release,code", [
    ("UE 5.6 能用 Nanite 吗？", "5.6", "missing_platform"),
    ("UE5.6 Mac 和 Windows 有什么区别？", "5.6", "missing_platform"),
    ("UE 5.5 Mac 对 Xcode 的要求", "5.6", "release_mismatch"),
    ("UE 5.6.1 Mac 的内存", "5.6", "release_mismatch"),
    ("UE 5.5 Mac 和 5.6 哪个好？UE 5.6", "5.6", "release_mismatch"),
    ("UE 5.6 Linux 的内存", "5.6", "no_reference"),
])
async def test_rewrite_cannot_expand_scope(question, release, code):
    consult = Consultation(question, [])
    outcome = await consult.search(GuideRequest(product="UE", release=release, query="Windows 系统"))
    assert outcome.code == code and not consult.offered


@pytest.mark.anyio
async def test_mac_question_ignores_a_windows_rewrite_and_rejects_other_version():
    consult = Consultation("虚幻引擎 5.6 在 Mac 上的 Xcode 版本？", [])
    packet = await consult.search(GuideRequest(product="Unreal Engine", release="5.6", query="Windows Xcode"))
    assert all(x["platform"] == "mac" and x["release"] == "5.6" for x in packet["passages"])
    assert "ue_mac_ide" in consult.offered
    for key in ("ue55_mac_ide", "ue_win_ide"):
        result = await consult.select(Citation(ids=[key]))
        assert result.code == "invalid_citation" and not consult.cited


@pytest.mark.anyio
async def test_unity_common_requirement_does_not_need_a_platform():
    consult = Consultation("Unity 6000.0 编辑器运行内存推荐多少？", [])
    await consult.search(GuideRequest(product="Unity", release="6.0", query="编辑器内存 Windows"))
    assert "unity_ram" in consult.offered
    assert all(PLATFORMS[k] == "all" for k in consult.offered)


@pytest.mark.anyio
async def test_repair_gives_actual_limit_and_does_not_replay_raw_arguments():
    model = AsyncMock(side_effect=[
        call("search_guide", product="Unity", release="6.0", query="Wayland Ubuntu 驱动"),
        call("cite_guide", ids=["unity_linux_wayland", "secret_argument", "unity_linux_os"]),
        call("cite_guide", ids=["unity_linux_wayland", "unity_linux_os"])])
    result = await run_agent_turn("Unity 6.0 Linux 上的 Wayland 门槛？", OrderTools(None),
                                   model, shopping=Shopping(None, False, None, []))
    messages, tools = model.call_args.args
    assert "上限 2" in messages[0]["content"] and "secret_argument" not in str(messages)
    assert [t["function"]["name"] for t in tools] == ["cite_guide"]
    assert [e["id"] for e in result["evidence"]] == ["unity_linux_wayland", "unity_linux_os"]


@pytest.mark.parametrize("problem", ["host", "duplicate", "date", "platform", "source"])
def test_index_rejects_bad_metadata(problem):
    item = deepcopy(GUIDES[0])
    if problem == "host":
        item["url"] = "https://www.solidworks.com.evil.example/"
    elif problem == "duplicate":
        item["sections"].append(item["sections"][0])
    elif problem == "date":
        item["reviewed"] = "2026-02-31"
    elif problem == "platform":
        item["platform"] = "other"
    else:
        item["native_filter"]["sources"] = ["ue_mac_ide"]
    with pytest.raises(ValueError):
        build_index([item])


def test_audit_labels_are_valid_and_do_not_require_unsupported_scopes():
    for _, q, target in json.loads((DATA/"engine_cases.json").read_text()):
        product, = mentioned(q)
        release, = versions(q)
        _, _, platforms = resolve_scope(q, [], product)
        for key in target:
            assert PLATFORMS[key] in platforms | {"all"}
            assert retrieval.DOCS[key]["release"] == release
            assert retrieval.DOCS[key]["product"].casefold() == product


def test_term_statistics_exclude_unrelated_versions_and_products():
    keys = ("ue55_mac_ide", "ue55_mac_os")
    df, avg_len = retrieval.corpus_stats(keys)
    assert df["xcode"] == 1 and df["nanite"] == 0 and avg_len > 0
    assert retrieval.lexical("Xcode", []) == []
    assert retrieval.lexical("Xcode", keys) == ["ue55_mac_ide"]


@pytest.mark.parametrize("release,canonical,tag,expected", [
    ("6000.2", "6.2", "unity62_linux_os", "24.04"),
    ("2022.3", "2022.3", "unity22_linux_os", "18.04"),
])
@pytest.mark.anyio
async def test_editor_versions_do_not_share_platform_evidence(release, canonical, tag, expected):
    turn = Consultation(f"Unity {release} Linux 支持哪些 Ubuntu 版本？", [])
    await turn.search(GuideRequest(product="Unity", release=release, query="Ubuntu 系统"))
    assert tag in turn.offered and expected in turn.offered[tag]["text"]
    assert all(doc["release"] == canonical for doc in turn.offered.values())
    assert all(PLATFORMS[key] in {"all", "linux"} for key in turn.offered)


def test_unreviewed_unity_patch_does_not_fall_back():
    assert versions("Unity 6000.2.1 适合 Mac 吗？") == {"6.2.1"}
    assert not retrieval.visible_keys("unity", "6.2.1", "mac", None)
