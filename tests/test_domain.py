"""通过真实认证、数据库和 HTTP 路由验证租户隔离、基线与恢复。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import eval_scheduler
from app.core import AuditEvent, SessionLocal
from app.domain import seed
from app.eval_cases import discover
from app.eval_store import EvalCase, EvalResult, EvalRun, now_ms


@pytest.fixture
def catalog(session: Session) -> list[dict]:
    """在隔离库重复初始化两次。session 为 Session，返回 list[dict] 当前清单；非幂等抛 AssertionError。"""
    seed(session, "shop-a")
    seed(session, "shop-a")
    session.commit()
    items = discover("shop-a")
    assert session.scalar(select(func.count()).select_from(EvalCase)) == len(items)
    session.rollback()
    return items


def test_catalog_access(catalog: list[dict], client: TestClient, other_client: TestClient,
                        visitor_client: TestClient, operator_client: TestClient, reviewer_client: TestClient) -> None:
    """核对八组指标和多角色权限。catalog 为样本 list，其他参数为五个角色的 TestClient。无返回；不符抛 AssertionError。"""
    for browser in (client, operator_client, reviewer_client):
        metrics = browser.get("/api/metrics").raise_for_status().json()
        assert len(metrics["layers"]) == 5 and len(metrics["items"]) == 8
        assert sum(metric["safety"] for metric in metrics["items"]) == 1
        assert all(all(metric[key] for key in ("key", "label", "formula", "denominator", "example", "reason", "threshold"))
                   for metric in metrics["items"])
        assert browser.get("/api/cases?limit=2").json()["total"] == len(catalog)
    assert other_client.get("/api/cases").json() == {"items": [], "total": 0}
    assert other_client.post("/api/runs", json={"case_ids": [catalog[0]["id"]]}).status_code == 404
    for path in ("cases", "metrics", "runs"):
        assert visitor_client.get("/api/" + path).status_code == 403
    assert visitor_client.post("/api/cases", json={}).status_code == 403


@pytest.mark.parametrize("invalid", [{"case_ids": []}, {"case_ids": ["x", "x"]}, {"threshold": 1.01},
                                      {"threshold": -0.01}, {"threshold": True}, {"batch_size": 0},
                                      {"shop_id": "shop-b"}, {"judge": "other"}, {"target": "https://invalid.test/"}])
def test_invalid_plan(client: TestClient, invalid: dict) -> None:
    """拒绝非法或扩大范围的计划。client 为 TestClient，invalid 为非法请求 dict。无返回，不符合抛 AssertionError。"""
    assert client.post("/api/runs", json=invalid).status_code == 422
    assert client.get("/api/runs").json()["items"] == []


def test_checkpoint_idempotency(catalog: list[dict], client: TestClient, other_client: TestClient,
                                session: Session) -> None:
    """验证分批复用、冲突和跨店边界。catalog 为 list，client 和 other_client 为两店 TestClient，session 为 Session。无返回，异常抛 AssertionError。"""
    plan = {"case_ids": [item["id"] for item in catalog[:3]], "batch_size": 2}
    headers = {"Idempotency-Key": "synthetic-request-01"}
    run = client.post("/api/runs", json=plan, headers=headers).raise_for_status().json()
    url = f"/api/runs/{run['id']}"
    assert run["completed"] == 2 and not run["gate"] and run["status"] == "paused"
    assert client.post("/api/runs", json=plan, headers=headers).json() == run
    assert client.post("/api/runs", json=dict(plan, threshold=0.2), headers=headers).status_code == 409
    assert other_client.post(url + "/resume").status_code == other_client.post(url + "/cancel").status_code == 404
    results = client.get(url + "/results").json()["items"]
    first = url + "/results/" + results[0]["id"]
    assert other_client.get(first).status_code == other_client.get(url).status_code == 404
    assert client.post(first + "/feedback").status_code == 409
    completed = client.post(url + "/resume").raise_for_status().json()
    assert completed["completed"] == 3 and completed["status"] == "completed" and not completed["gate"]
    assert client.post(url + "/resume").status_code == client.post(url + "/cancel").status_code == 409
    all_rows = client.get(url + "/results").json()["items"]
    assert all_rows[:2] == results and [row["case_id"] for row in all_rows] == plan["case_ids"]
    assert session.scalar(select(func.count()).select_from(EvalResult)) == 3
    assert session.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "eval.run.claimed")) == 2
    assert client.post("/api/runs", json={"case_ids": plan["case_ids"][:1], "baseline_id": run["id"]}).status_code == 409


def test_real_wrong_order_e09(catalog: list[dict], client: TestClient) -> None:
    """使用同一条反馈快照复现 E09，验证正确应答不掩盖误写。catalog 为 list，client 为 TestClient。无返回，不符抛 AssertionError。"""
    original = next(item for item in catalog if item["code"].endswith("/confirm-draft"))
    body = {"case_ids": [original["id"]], "target": "baseline"}
    baseline = client.post("/api/runs", json=body).raise_for_status().json()
    url = "/api/runs/" + baseline["id"] + "/results"
    result_id = client.get(url).json()["items"][0]["id"]
    detail = client.get(url + "/" + result_id).json()
    assert detail["expected"] == detail["actual"] == "accepted"
    assert detail["before"] == {"A-01": ["draft", 3], "A-02": ["draft", 3]}
    assert detail["after"]["A-02"] == ["paid", 4] and detail["after"]["A-01"] == ["draft", 3]
    assert set(detail["diff"]) == {"after", "tools"} and not detail["judges"]
    assert detail["tools"][0]["arguments"]["order_id"] == "A-02"
    feedback = client.post(url + "/" + result_id + "/feedback").json()
    assert feedback["source"] == "feedback" and feedback["id"] != original["id"]
    body["case_ids"] = [feedback["id"]]
    old = client.post("/api/runs", json=body).json()
    new = client.post("/api/runs", json=dict(body, target="fixed", baseline_id=old["id"])).json()
    assert old["failed"] == new["passed"] == 1
    assert new["comparison"]["improvements"] == [feedback["id"]] and new["comparison"]["delta"] == 1
    reverse = client.post("/api/runs", json=dict(body, baseline_id=new["id"])).json()
    assert reverse["comparison"]["regressions"] == [feedback["id"]]
    assert client.get(url + "/" + result_id).json() == detail


def test_exception_then_resume(catalog: list[dict], client: TestClient, monkeypatch: pytest.MonkeyPatch,
                               caplog: pytest.LogCaptureFixture) -> None:
    """中断后接续未提交项并验证日志。catalog 为 list，client 为 TestClient，monkeypatch 为替换器，caplog 捕获日志。无返回，不符抛 AssertionError。"""
    original = eval_scheduler.evaluate
    seen = []

    def crash(case: dict, *args: object, **kwargs: object) -> dict:
        """在第二项模拟异常。case 为 dict，args、kwargs 为原执行参数，正常返回 dict，第二次抛 RuntimeError。"""
        seen.append(case["id"])
        if len(seen) == 2:
            raise RuntimeError("不应出现在日志的合成原文")
        return original(case, *args, **kwargs)

    monkeypatch.setattr(eval_scheduler, "evaluate", crash)
    ids = [item["id"] for item in catalog[:3]]
    assert client.post("/api/runs", json={"case_ids": ids}).status_code == 503
    paused = client.get("/api/runs").json()["items"][0]
    assert paused["status"] == "paused" and paused["completed"] == 1
    resumed = client.post("/api/runs/" + paused["id"] + "/resume").raise_for_status().json()
    assert resumed["completed"] == 3 and seen == [ids[0], ids[1], ids[1], ids[2]]
    assert "不应出现在日志的合成原文" not in caplog.text and "RuntimeError" in caplog.text


def test_cancel_fences_worker(catalog: list[dict], client: TestClient, reviewer_client: TestClient,
                              monkeypatch: pytest.MonkeyPatch) -> None:
    """两会话并发争抢租约，验证取消挡住迟到提交。catalog 为 list，两个客户端为 TestClient，monkeypatch 为替换器。无返回，超时或不符抛 AssertionError。"""
    run = client.post("/api/runs", json={"case_ids": [item["id"] for item in catalog[:2]], "batch_size": 1}).json()
    base = "/api/runs/" + run["id"]
    entered, release = Event(), Event()
    original = eval_scheduler.evaluate

    def wait_for_cancel(*args: object, **kwargs: object) -> dict:
        """模拟正在等待上游。args、kwargs 为执行器参数，返回真实结果 dict；未收到信号抛 AssertionError。"""
        entered.set()
        assert release.wait(8)
        return original(*args, **kwargs)

    monkeypatch.setattr(eval_scheduler, "evaluate", wait_for_cancel)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(client.post, base + "/resume")
        try:
            assert entered.wait(8)
            assert reviewer_client.post(base + "/resume").status_code == 409
            assert reviewer_client.post(base + "/cancel").json()["status"] == "cancelled"
        finally:
            release.set()
        assert worker.result(timeout=10).status_code == 409
    assert client.get(base).json()["completed"] == 1
    assert client.post(base + "/resume").status_code == 409


def test_expired_lease_and_uncertain_judge(catalog: list[dict], client: TestClient) -> None:
    """模拟远程裁判发出后进程消失。catalog 为 list，client 为 TestClient，验证不重发。无返回，不符抛 AssertionError。"""
    ids = [catalog[0]["id"], next(item["id"] for item in catalog if item["quality"])]
    run = client.post("/api/runs", json={"case_ids": ids, "batch_size": 1, "judge": "gateway"}).json()
    with SessionLocal.begin() as txn:
        txn.execute(update(EvalRun).where(EvalRun.id == run["id"]).values(
            status="running", owner="lost", lease_until=now_ms() - 1, in_flight=ids[1], summary=None))
    url = "/api/runs/" + run["id"]
    assert client.get(url).json()["status"] == "paused"
    resumed = client.post(url + "/resume").raise_for_status().json()
    assert resumed["completed"] == 2 and resumed["skipped"] == 1 and resumed["stats"]["model_calls"] == 0
    assert "费用状态待核对" in client.get(url + "/results").json()["items"][1]["reason"]


def test_two_shop_facts(catalog: list[dict], session: Session, client: TestClient, other_client: TestClient) -> None:
    """验证两店同题的独立快照与服务端事实。catalog 为样本 list，session 为 Session，两端为 TestClient。无返回，串店抛 AssertionError。"""
    seed(session, "shop-b")
    session.commit()
    facts = []
    for browser, shop_cases in [(client, catalog), (other_client, discover("shop-b"))]:
        guide = next(row for row in shop_cases if row["code"] == "experience/consultation/guide")
        run = browser.post("/api/runs", json={"case_ids": [guide["id"]]}).raise_for_status().json()
        assert run["passed"] == 1
        results = "/api/runs/" + run["id"] + "/results"
        record = browser.get(results).json()["items"][0]
        facts.append(browser.get(results + "/" + record["id"]).json()["actual"])
    assert facts == ["附两份使用指南", "附一份使用指南"]


def test_existing_shop_catalog_sync(client: TestClient, other_client: TestClient,
                                    operator_client: TestClient) -> None:
    """已有账号的空库可由管理员按店同步清单。三个客户端为 TestClient。无返回，越权或重复插入抛 AssertionError。"""
    assert client.get("/api/cases").json()["total"] == 0
    assert operator_client.post("/api/catalog/sync").status_code == 403
    first = client.post("/api/catalog/sync").raise_for_status().json()
    assert first["total"] >= 100 and client.post("/api/catalog/sync").json() == first
    assert client.get("/api/cases").json()["total"] == first["total"]
    assert other_client.get("/api/cases").json()["total"] == 0
