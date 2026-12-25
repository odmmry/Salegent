"""协议边界对调用方保持一致。"""
import pytest

from app.runtime.tool_result import Feedback, Status, Stop, ToolResult


@pytest.mark.parametrize("output, expected", [
    (dict(products=[]), Status.SUCCESS),
    (Feedback("empty", "no_matches", {}), Status.NO_MATCH),
    (Feedback("clarify", "missing_release", {}), Status.MISSING_INFORMATION),
    (Feedback("clarify", "software_conflict", {}), Status.CONFLICT),
    (Feedback("clarify", "invalid_citation", {}), Status.UNVERIFIED),
    (Feedback("unavailable", "orders_unavailable", {}), Status.UNAVAILABLE),
    (Stop("preview", "核对商品"), Status.CONFIRMATION_REQUIRED),
    (Stop("login_required"), Status.FORBIDDEN),
])
def test_tool_protocol(output, expected):
    result = ToolResult.from_output(output)
    assert result.status == expected
    if isinstance(output, Stop):
        with pytest.raises(ValueError):
            result.observation()
    else:
        observation = result.observation()
        assert observation["status"] == expected.value
        assert set(observation) == {"data", "issue", "status"}


def test_reject_unspecified_error():
    with pytest.raises(ValueError):
        ToolResult.from_output({"error": "private detail"})
