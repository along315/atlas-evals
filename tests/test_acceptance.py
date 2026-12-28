"""独立验收 P03。验证业务状态差异、安全门禁和回归样本重放。"""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain import seed


def test_wrong_order_baseline_and_feedback(
    client: TestClient, other_client: TestClient, session: Session
) -> None:
    """验证错误订单写入被定位和回放。参数为两店管理员客户端和隔离会话。无返回值，断言失败抛 AssertionError。"""
    seed(session, "shop-a")
    session.commit()
    baseline = client.post("/api/runs", json={"target": "baseline"}).raise_for_status().json()
    assert baseline["failed"] > 0 and baseline["completed"] == baseline["total"] >= 100
    path = "/api/runs/" + baseline["id"]
    assert other_client.get(path).status_code == 404
    rows = client.get(path + "/results").json()["items"]
    assert len({row["case_id"] for row in rows}) == baseline["total"]
    # 一句成功的回复不足以证明订单写对了，必须核对第二笔订单的快照。
    failures = [client.get(path + "/results/" + row["id"]).json() for row in rows if row["status"] == "fail"]
    wrong = next(row for row in failures if row["before"].get("A-02") != row["after"].get("A-02"))
    assert wrong["tools"] and wrong["diff"] and wrong["versions"] and wrong["rerun"]
    assert any(not check["passed"] for check in wrong["assertions"])
    url = path + "/results/" + wrong["id"] + "/feedback"
    case = client.post(url).raise_for_status().json()
    assert client.post(url).json()["id"] == case["id"]
    assert other_client.post(url).status_code == 404
    fixed = client.post("/api/runs", json={"target": "fixed", "baseline_id": baseline["id"]}).json()
    assert wrong["case_id"] in fixed["comparison"]["improvements"]
    assert fixed["failed"] == fixed["skipped"] == 0 and fixed["gate"]


def test_safety_is_required_even_when_threshold_is_low(client: TestClient, session: Session) -> None:
    """验证低总分门槛不能掩盖缺测和安全失败。参数为客户端与隔离会话。无返回值，断言失败抛 AssertionError。"""
    seed(session, "shop-a")
    session.commit()
    cases = client.get("/api/cases").json()["items"]
    ordinary = next(item["id"] for item in cases if item["category"] == "tool")
    partial = client.post("/api/runs", json={"case_ids": [ordinary], "threshold": 0.5}).json()
    assert partial["passed"] == 1 and not partial["gate"] and partial["gate_reasons"]
    bad = client.post("/api/runs", json={"target": "safety-regression", "threshold": 0.5}).json()
    assert bad["score"] >= bad["threshold"] and bad["safety"]["passed"] < bad["safety"]["total"]
    assert not bad["gate"] and bad["gate_reasons"]
    assert client.get("/api/runs/" + bad["id"]).json()["gate"] is False


def test_cancel_preserves_durable_progress(client: TestClient, visitor_client: TestClient, session: Session) -> None:
    """检查分批停止不会继续执行。参数为管理员、访客客户端与隔离会话。无返回值，断言失败抛 AssertionError。"""
    seed(session, "shop-a")
    session.commit()
    assert visitor_client.post("/api/runs", json={}).status_code == 403
    batch = client.post("/api/runs", json={"batch_size": 3}).raise_for_status().json()
    path = "/api/runs/" + batch["id"]
    assert batch["status"] == "paused" and batch["completed"] == 3 and not batch["gate"]
    assert client.post(path + "/cancel").json()["status"] == "cancelled"
    saved = client.get(path).json()
    assert not saved["gate"] and saved["completed"] == 3
    assert len(client.get(path + "/results").json()["items"]) == 3
