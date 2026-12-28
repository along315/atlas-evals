"""检查本地模型、显式离线以及模型与可验证事实冲突时的处理。"""
import json

import pytest

from app import llm
from app.core import Actor
from app.domain import RunInput
from app.eval_adapters import Unavailable
from app.eval_engine import assess_answer


@pytest.mark.parametrize("source", ["cli", "appkey"])
def test_literal_conflict(monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    """用补丁对象和模型来源 str 验证原始判定与转人工记录，返回空，失败抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_LLM_MODE", source)
    assert RunInput().judge == "shared"

    def disagree(body: dict) -> dict:
        """检查结构化裁判请求 dict，返回相反结论 dict，协议偏差抛 AssertionError。"""
        assert body["response_format"] == {"type": "json_object"}
        content = json.dumps({"passed": False, "confidence": 0.98})
        return {"source": source, "model": "controlled", "choices": [{"message": {"content": content}}]}

    monkeypatch.setattr(llm, "complete", disagree)
    trace = {"expected": "附两份指南", "actual": "附两份指南", "judges": []}
    with pytest.raises(Unavailable, match="人工复核"):
        assess_answer(trace, Actor("qa", "reviewer", "shop-a", "复核"), "shared")
    assert [row["tier"] for row in trace["judges"]] == ["lite", "pro"]
    for row in trace["judges"]:
        assert row["conflict"] == "identical_answer_rejected"
        assert row["cost_cents"] is None and row["provider_mode"] == source
