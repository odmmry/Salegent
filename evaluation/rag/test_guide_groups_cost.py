"""用本地假响应检查整批请求硬上限，包括并发和网络失败。"""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from eval_guide_groups import RequestLimit, selected_cases, score
from app.memory.compression import BudgetExceeded


def select(ids=None, all_cases=False, limit=None):
    return selected_cases(NS(live=True, ids=ids, all=all_cases, max_calls=limit))


@pytest.mark.parametrize("ids,limit", [(None, 10), ("v25", None), ("v25", 0), ("v25,v25", 1), ("unknown", 2)])
def test_implicit_or_invalid_paid_run_is_rejected(ids, limit):
    with pytest.raises(ValueError):
        select(ids, limit=limit)


def test_small_run_counts_only_requested_cases():
    sample = select("extra_08,v25", limit=8)
    assert [c[0] for c in sample] == ["extra_08", "v25"]
    report = score([dict(id=k, question=q, actual=gold, reason="partial" if partial else "answered",
                         groups=2, retried=False, calls=2, reads=2) for k,q,gold,partial in sample], sample)
    assert report["count"] == 2 and not report["mismatch"]


def test_network_failure_and_concurrent_attempts_share_limit():
    async def run():
        quota = RequestLimit(3)
        data = dict(attempts=0, reported=0, input_tokens=0, output_tokens=0, blocked=False)
        unavailable = AsyncMock(side_effect=TimeoutError)
        with pytest.raises(TimeoutError):
            await quota.invoke(unavailable, data)
        model = AsyncMock(return_value=NS(usage=NS(prompt_tokens=120, completion_tokens=20)))
        results = await asyncio.gather(*(quota.invoke(model, data) for _ in range(8)), return_exceptions=True)
        assert sum(isinstance(x, BudgetExceeded) for x in results) == 6
        assert model.await_count == 2
        assert data == dict(attempts=3, reported=2, input_tokens=240, output_tokens=40, blocked=True)
    asyncio.run(run())


def test_paid_path_with_local_model_double(tmp_path, monkeypatch):
    """使用假客户端走实际回归入口，拒绝发起第二次请求，不需要外部凭据。"""
    from openai.types.chat import ChatCompletionMessage
    from app.api import chat as chat_api
    from eval_guide_groups import live

    create = AsyncMock(return_value=NS(
        usage=NS(prompt_tokens=36, completion_tokens=8),
        choices=[NS(message=ChatCompletionMessage(role="assistant", content="请补充具体要求。"))]))

    class LocalClient:
        async def __aenter__(self):
            return NS(chat=NS(completions=NS(create=create)))

        async def __aexit__(self, *args):
            return False

    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setenv("OPENAI_MODEL_ID", "test-only")
    monkeypatch.setattr(chat_api, "AsyncOpenAI", lambda **kwargs: LocalClient())
    monkeypatch.setattr(chat_api, "balance", chat_api.BalanceGuard())
    rows = asyncio.run(live(tmp_path, select("extra_08,v25", limit=1), 1))
    assert create.await_count == 1
    assert sum(r["input_tokens"] for r in rows) == 36
    assert sum(r["output_tokens"] for r in rows) == 8
