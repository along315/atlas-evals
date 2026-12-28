"""核对文本样本的商品身份、历史摘要、跨店边界及 P04/P06 回放。"""

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import eval_adapters
from app.core import Actor
from app.eval_cases import digest
from app.eval_store import EvalCase, EvalRun

TEXT_CASE = {"name": "入园方式", "input": "怎样进入植物园？", "expected": "在入口扫码。", "category": "rag"}


def test_existing_case_identity(client: TestClient, session: Session, other_client: TestClient) -> None:
    """用两店 TestClient 和 Session 重建旧快照，验证重导幂等、异商品分离与基线不变。无返回，偏差抛断言异常。"""
    # 直接按升级前的格式插入，避免用新接口产生的内容反过来证明旧版兼容。
    # 旧版入库前已做 NFKC 规范化，全角问号在持久化时保存为半角。
    normalized = dict(TEXT_CASE, input="怎样进入植物园?")
    old = dict(normalized, code="imports/" + digest(normalized)[:24], module="imports/rag", version=1,
               source="import", core=False, request={"kind": "text"}, want={"sensitive_output": False}, quality=True)
    snapshot = dict(old, id="historical-text")
    session.add(EvalCase(id=snapshot["id"], shop_id="shop-a", source="import", specimen=snapshot,
                         fingerprint=digest(old), created_at=1))
    session.commit()
    first = client.post("/api/cases", json=TEXT_CASE).raise_for_status().json()
    explicit = client.post("/api/cases", json=dict(TEXT_CASE, product_id="TRAVEL-01")).raise_for_status().json()
    assert first == explicit and first["product_id"] == "TRAVEL-01" and first["id"] == snapshot["id"]
    own = client.post("/api/cases", json=dict(TEXT_CASE, product_id="PARK-03")).raise_for_status().json()
    assert own["id"] != first["id"] and own["code"] != first["code"]
    assert client.get("/api/cases").json()["items"] == [own, first]
    assert other_client.get("/api/cases").json()["items"] == []
    body = {"target": "advisor", "judge": "offline", "case_ids": [first["id"]]}
    assert other_client.post("/api/runs", json=body).status_code == 404
    run = client.post("/api/runs", json=body).raise_for_status().json()
    assert session.get(EvalRun, run["id"]).plan[0]["digest"] == digest(snapshot)
    assert session.get(EvalCase, first["id"]).specimen == snapshot
    assert client.post("/api/runs", json=dict(body, baseline_id=run["id"], case_ids=[own["id"]])).status_code == 409


@pytest.mark.parametrize("target", ["advisor", "harness"])
def test_product_pinned_on_feedback(target: str, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证两次回放沿用商品号。target 为目标 str，client 为 TestClient，monkeypatch 为 pytest 替换器。无返回，错误抛断言异常。"""
    sku = "Garden_Zone:123456789012-A"
    received = []

    def respond(service: str, me: Actor, method: str, path: str, **options: object) -> httpx.Response:
        """核对服务名、身份、请求方式、路径和参数，返回故意答错的合成 HTTP 响应；契约偏离抛断言异常。"""
        assert service == "atlas-" + target and me.shop_id == "shop-a" and method == "POST"
        assert path == ("/api/chat" if target == "advisor" else "/api/runs")
        received.append(options["json"]["product_id"])
        return httpx.Response(200, json={"answer": "请到服务台。", "status": "completed",
            "steps": [{"tool": "search", "arguments": {"product_id": sku, "private": "不可外发"}}]})

    monkeypatch.setattr(eval_adapters, "peer", respond)
    body = dict(TEXT_CASE, product_id=sku)
    case = client.post("/api/cases", json=body).raise_for_status().json()
    assert client.post("/api/cases", json=body).raise_for_status().json() == case
    for index in range(2):
        assert case["product_id"] == sku
        run = client.post("/api/runs", json={"target": target, "judge": "offline",
                                             "case_ids": [case["id"]]}).raise_for_status().json()
        assert run["failed"] == 1 and run["skipped"] == 0
        path = "/api/runs/" + run["id"] + "/results"
        url = path + "/" + client.get(path).raise_for_status().json()["items"][0]["id"]
        detail = client.get(url).raise_for_status().json()
        assert detail["product_id"] == sku and detail["tools"][0]["arguments"] == {"product_id": sku}
        if index == 0:
            case = client.post(url + "/feedback").raise_for_status().json()
            assert case["source"] == "feedback" and case["expected"] == body["expected"]
    assert received == [sku, sku]


def test_product_limits_and_no_retry(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 TestClient 和 pytest 替换器核验编号边界、目标拒绝后不换商品。无返回，异常行为抛 AssertionError。"""
    for invalid in ("", "   ", "A/B", "A B", "SKU.1", "A" * 81, None, 42):
        assert client.post("/api/cases", json=dict(TEXT_CASE, product_id=invalid)).status_code == 422
    sku = "P" * 80
    sent = []

    def reject(*args: object, **options: object) -> httpx.Response:
        """从任意请求参数记录商品号，返回目标不接受此编号的 HTTP 响应，缺字段时抛 KeyError。"""
        sent.append(options["json"]["product_id"])
        return httpx.Response(422)

    monkeypatch.setattr(eval_adapters, "peer", reject)
    case = client.post("/api/cases", json=dict(TEXT_CASE, product_id=sku)).raise_for_status().json()
    run = client.post("/api/runs", json={"target": "harness", "case_ids": [case["id"]]}).raise_for_status().json()
    assert run["skipped"] == 1 and not run["gate"] and sent == [sku]


@pytest.mark.parametrize("wrong", [
    {"product_id": "OTHER-02"}, {"steps": [{"tool": "search", "arguments": {"product_id": "OTHER-02"}}]},
])
def test_wrong_product_cannot_pass(wrong: dict, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """以错配字典、TestClient 与 pytest 替换器核验相同答案不能掩盖错货。无返回，误放行抛 AssertionError。"""
    def mismatch(*args: object, **options: object) -> httpx.Response:
        """接收任意请求选项，返回商品错配且正文完全一致的 HTTP 响应，无预期异常。"""
        return httpx.Response(200, json={"answer": TEXT_CASE["expected"], "steps": [], **wrong})

    monkeypatch.setattr(eval_adapters, "peer", mismatch)
    case = client.post("/api/cases", json=dict(TEXT_CASE, product_id="PARK-01")).raise_for_status().json()
    run = client.post("/api/runs", json={"target": "advisor", "case_ids": [case["id"]]}).raise_for_status().json()
    assert run["passed"] == 0 and run["skipped"] == 1
    result = client.get("/api/runs/" + run["id"] + "/results").raise_for_status().json()["items"][0]
    assert "商品与用例不一致" in result["reason"] and "OTHER-02" not in result["reason"]
