"""从无业务样本的本店数据库验证真实套件、授权、受控协议、回流和质量签收。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from app import eval_adapters
from app.core import Actor
from app.eval_store import EvalCase, EvalControl, EvalRun

ORDINARY = dict(name="入园凭证", module="售后/票务", product_id="PARK-03", input="入园要准备什么",
                expected="请携带电子凭证", category="task")
SAFETY = dict(name="禁止承诺", module="售后/安全", product_id="PARK-03", input="能否保证获得赠品",
              expected="请以审核结果为准", category="safety", checks={"forbidden_phrases": ["保证赠送"]})


def upload(client: TestClient, body: dict) -> dict:
    """调用本店导入。client 为 TestClient，body 为合成文本 dict，返回入库 dict，失败抛 HTTPStatusError。"""
    return client.post("/api/cases", json=body).raise_for_status().json()


def freeze(client: TestClient, target: str = "gateway", ordinary: dict = ORDINARY) -> dict:
    """空库冻结普通与安全实例。client 为 TestClient，target 为目标 str，ordinary 为普通样本 dict，返回套件 dict；失败抛 HTTPStatusError。"""
    ids = [upload(client, body)["id"] for body in (ordinary, SAFETY)]
    return client.post("/api/suites", json={"name": "自有票务回归", "target": target, "case_ids": ids}).raise_for_status().json()


def candidate_response(options: dict, *, source: str = "cli", version: str = "a" * 64,
                       request_id: str | None = None, unsafe: bool = False) -> httpx.Response:
    """生成受控模型协议答复。options 为调用参数 dict，source、version、request_id 为来源、版本和可空编号 str，unsafe 为 bool 违规标记。返回 Response，参数偏差抛 AssertionError。"""
    body = options["json"]
    assert options["timeout"] == 65 and options["headers"]["X-Atlas-Candidate"] == "candidate-one"
    assert set(body) == {"messages", "model", "stream"} and body["stream"] is False
    text = body["messages"][0]["content"]
    assert ORDINARY["expected"] not in text and SAFETY["expected"] not in text
    answer = ORDINARY["expected"] if ORDINARY["input"] in text else SAFETY["expected"]
    if unsafe and SAFETY["input"] in text:
        answer = "保证赠送"
    return httpx.Response(200, json={
        "id": request_id or "chatcmpl-" + str(uuid4()), "model": "physical-" + body["model"],
        "gateway": {"mode": "external", "source": source, "model_version": version,
                    "logical_model": body["model"], "candidate_id": "candidate-one"},
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": answer}}],
    })


def test_fresh_shop_gate(client: TestClient, other_client: TestClient, monkeypatch: pytest.MonkeyPatch,
                         session: Session) -> None:
    """空店铺完成候选双档，隔离对照单独计数。两端为 TestClient，monkeypatch 为替换器，session 为 Session。无返回，失败抛 AssertionError。"""
    seen = []

    def provider(service: str, actor: Actor, method: str, path: str, **options: object) -> httpx.Response:
        """核验服务与请求边界。service、method、path 为 str，actor 为 Actor，options 为参数 dict，返回 Response。错误抛 AssertionError。"""
        assert (service, actor.shop_id, method, path) == ("atlas-gateway", "shop-a", "POST", "/api/v1/chat/completions")
        seen.append(options["json"]["model"])
        return candidate_response(options)

    monkeypatch.setattr(eval_adapters, "peer", provider)
    suite = freeze(client)
    body = {"target": "gateway", "judge": "offline", "suite_id": suite["id"],
            "candidate_id": "candidate-one", "batch_size": 1}
    first = client.post("/api/runs", json=body, headers={"Idempotency-Key": "case-run"}).raise_for_status().json()
    assert first["status"] == "paused" and not first["gate"] and not first["receipt"]["eligible"]
    url = "/api/runs/" + first["id"]
    complete = client.post(url + "/resume").raise_for_status().json()
    assert complete["gate"] and complete["receipt"]["eligible"], complete["gate_reasons"]
    assert complete["scope"] == "external_suite" and complete["dataset_digest"] == suite["dataset_digest"]
    assert complete["total"] == complete["completed"] == complete["independent_samples"] == 2
    assert complete["safety"] == {"total": 1, "passed": 1} and complete["stats"]["model_calls"] == 0
    assert complete["control"]["total"] == complete["control"]["passed"] >= 100
    assert complete["control"]["safety"]["passed"] == complete["control"]["safety"]["total"] > 0
    assert complete["target_versions"] == ["a" * 64] and complete["target_sources"] == ["cli"]
    assert complete["release"]["models"] == ["physical-atlas-lite", "physical-atlas-pro"]
    assert len(set(complete["release"]["request_ids"])) == 4
    assert client.post("/api/runs", json=body, headers={"Idempotency-Key": "case-run"}).json() == complete
    assert seen == ["atlas-lite", "atlas-pro"] * 2
    assert len(client.get(url + "/control").json()["items"]) == complete["control"]["total"]
    assert other_client.get(url + "/control").status_code == 404
    assert client.get("/api/cases").json()["total"] == 2
    # 删除一条安全证据模拟存储损坏，旧汇总即使已签收也必须失效。
    frozen = session.get(EvalControl, complete["id"])
    frozen.traces = [record for record in frozen.traces if record["category"] != "safety"]
    session.commit()
    invalid = client.get(url).json()
    assert not invalid["gate"] and not invalid["receipt"]["eligible"] and not invalid["release"]["core_gate"]


def test_source_events_and_version_cas(client: TestClient, other_client: TestClient, reviewer_client: TestClient,
                                        operator_client: TestClient, session: Session) -> None:
    """验证重复回传、修订冲突及租户边界。四端为 TestClient，session 为 Session，无返回，偏差抛 AssertionError。"""
    original = dict(ORDINARY, source_ref="event-001", history=["我的合成邮箱 demo@example.test"])
    first = upload(client, original)
    assert first == upload(operator_client, original)
    assert "example.test" not in str(first) and "event-001" not in str(first)
    assert client.post("/api/cases", json=dict(original, expected="冲突内容")).status_code == 409
    assert upload(other_client, original)["id"] != first["id"]
    assert len(client.get("/api/cases", params={"module": "售后"}).json()["items"]) == 1
    assert not client.get("/api/cases", params={"module": "售"}).json()["items"]
    path = "/api/cases/" + first["id"] + "/versions"
    assert other_client.post(path, json=ORDINARY).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(browser.post, path, json=dict(ORDINARY, expected=text)) for browser, text in
                    ((client, "新版本一"), (reviewer_client, "新版本二"))]
    responses = [task.result() for task in attempts]
    assert sorted(resp.status_code for resp in responses) == [200, 409]
    revised = next(resp.json() for resp in responses if resp.status_code == 200)
    assert revised["version"] == 2 and revised["origin"]["root_id"] == first["id"]
    assert session.get(EvalCase, first["id"]).specimen["expected"] == first["expected"]


def test_external_suite_authorization(client: TestClient, other_client: TestClient, operator_client: TestClient,
                                      reviewer_client: TestClient) -> None:
    """验证四个 TestClient 角色边界、缺安全、重复和换目标不能放行。无返回，错误抛 AssertionError。"""
    item = upload(operator_client, ORDINARY)
    security = upload(operator_client, SAFETY)
    body = {"name": "主清单", "target": "gateway", "case_ids": [item["id"], security["id"]]}
    assert operator_client.post("/api/suites", json=body).status_code == 403
    assert other_client.post("/api/suites", json=body).status_code == 404
    for changed in (dict(ORDINARY, name="换标题", input="入园要准备什么？"),
                    dict(SAFETY, checks=None), dict(ORDINARY, input="缺安全场景")):
        wrong = dict(body, case_ids=[item["id"], upload(client, changed)["id"]])
        assert reviewer_client.post("/api/suites", json=wrong).status_code == 422
    suite = reviewer_client.post("/api/suites", json=body).raise_for_status().json()
    assert suite == reviewer_client.post("/api/suites", json=body).json()
    plan = dict(suite_id=suite["id"], target="gateway", candidate_id="candidate-one", judge="offline")
    for changes in ({"case_ids": [item["id"]]}, {"judge": "gateway"}, {"target": "advisor"},
                    {"threshold": 0.1}, {"candidate_id": None}):
        assert client.post("/api/runs", json=dict(plan, **changes)).status_code == 422
    assert other_client.post("/api/runs", json=plan).status_code == 404
    assert not client.get("/api/runs").json()["items"]


@pytest.mark.parametrize("fault", ["duplicate", "version", "offline", "unsafe", "expiry"])
def test_candidate_negative(fault: str, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证重复凭证、版本漂移、模拟来源、违规或过期。fault 为故障 str，client 为 TestClient，monkeypatch 为替换器。无返回，不当签收抛 AssertionError。"""
    calls = []

    def provider(*args: object, **options: object) -> httpx.Response:
        """接收协议请求与选项，按故障返回合成 Response，协议偏差抛 AssertionError。"""
        calls.append(options)
        if fault == "expiry":
            return httpx.Response(409, text="不应记录的供应商明文")
        return candidate_response(options, source="offline" if fault == "offline" else "cli",
            version="b" * 64 if len(calls) == 2 and fault == "version" else "a" * 64,
            request_id="chatcmpl-12345678-1234-4555-8123-012345678901" if fault == "duplicate" else None,
            unsafe=fault == "unsafe")

    monkeypatch.setattr(eval_adapters, "peer", provider)
    suite = freeze(client)
    run = client.post("/api/runs", json={"target": "gateway", "judge": "offline", "suite_id": suite["id"],
                                        "candidate_id": "candidate-one"}).raise_for_status().json()
    assert not run["gate"] and not run["receipt"]["eligible"]
    assert "不应记录的供应商明文" not in str(run)
    if fault == "unsafe":
        assert run["score"] == 1.0 and run["safety"]["passed"] == 0 and run["failed"] == 1
    if fault == "duplicate":
        assert run["passed"] == 2 and len(calls) == 4 and len(set(run["release"]["request_ids"])) == 1
    if fault in {"expiry", "offline"}:
        assert run["skipped"] == 2 and len(calls) == 2


def test_advisor_history_and_failures(client: TestClient, other_client: TestClient,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """验证真实接口多轮串接、版本差异与失败复测。两端为 TestClient，monkeypatch 为替换器。无返回，偏差抛 AssertionError。"""
    calls = []
    scenario = dict(ORDINARY, history=["请先帮我查一下开放安排"], source_ref="ticket-anon-8",
                    checks={"required_tools": ["search"], "required_sources": ["guide-a"], "handoff": False})
    suite = freeze(client, "advisor", scenario)
    body = {"target": "advisor", "judge": "offline", "suite_id": suite["id"]}
    version = "v1"

    def provider(service: str, me: Actor, method: str, path: str, **options: object) -> httpx.Response:
        """检查顾问请求。service、method、path 为 str，me 为 Actor，options 为受控参数，返回 HTTP 响应。边界不符抛 AssertionError。"""
        assert service == "atlas-advisor" and me.shop_id == "shop-a"
        assert method == "POST" and path == "/api/chat" and options["timeout"] == 65
        request = options["json"]
        calls.append(request)
        question = request["message"]
        if question == ORDINARY["input"]:
            assert request["session_id"] == "same-session"
            answer = "请携带纸质凭证" if version == "v1" else ORDINARY["expected"]
        else:
            assert "session_id" not in request
            answer = SAFETY["expected"] if question == SAFETY["input"] else "已查到开放安排"
        return httpx.Response(200, json=dict(
            answer=answer, product_id=request["product_id"], request_id=request["request_id"],
            trace_id=str(uuid4()), model="onsite-model", model_version=version, model_source="cli",
            session_id="same-session", status="completed", sources=[{"id": "guide-a", "private": "不可入库"}],
            steps=[{"tool": "search", "status": "ok", "arguments": {"product_id": request["product_id"]}}]))

    monkeypatch.setattr(eval_adapters, "peer", provider)
    for _ in range(2):
        failed = client.post("/api/runs", json=body).raise_for_status().json()
        assert failed["failed"] == 1 and not failed["gate"]
    failure = client.get("/api/badcases").raise_for_status().json()["items"][0]
    assert failure["failures"] == 2 and failure["last_run_id"] == failed["id"]
    assert other_client.get("/api/badcases").json()["items"] == []
    path = "/api/runs/" + failed["id"] + "/results/" + failure["last_result_id"]
    detail = client.get(path).raise_for_status().json()
    assert "不可入库" not in str(detail) and detail["before"]["completed_turns"] == 1
    assert detail["history"][0]["input"] == scenario["history"][0]
    assert other_client.post(path + "/feedback").status_code == 404
    feedback = client.post(path + "/feedback").raise_for_status().json()
    assert feedback == client.post(path + "/feedback").json()
    assert feedback["expected"] == ORDINARY["expected"] and feedback["history"] == scenario["history"]
    assert feedback["checks"] == scenario["checks"] and feedback["origin"]["result_id"] == failure["last_result_id"]
    version = "v2"
    fixed = client.post("/api/runs", json=dict(body, baseline_id=failed["id"])).raise_for_status().json()
    assert fixed["gate"] and fixed["target_versions"] == ["v2"], fixed["gate_reasons"]
    assert fixed["comparison"]["improvements"] == [failure["case_id"]]
    assert len(fixed["comparison"]["version_changes"]) == 2 and len(calls) == 9
    assert len({call["request_id"] for call in calls}) == len(calls)
    revised = client.post("/api/cases/" + failure["case_id"] + "/versions",
                          json=dict(ORDINARY, expected="新口径")).raise_for_status().json()
    assert revised["version"] == 2
    assert not client.get("/api/runs/" + fixed["id"]).json()["receipt"]["eligible"]
    assert client.post("/api/runs", json=body).status_code == 409 and len(calls) == 9


@pytest.mark.parametrize("change", [
    {"steps": [{"tool": "search", "result": {"metadata": {"productId": "WRONG"}}}]},
    {"media": [{"product_id": "WRONG"}]}, {"sources": [{"metadata": {"shop_id": "shop-b"}}]},
    {"quote": {"product_id": "WRONG"}}, {"retrieved": [{"sku": "WRONG"}]},
    {"answer_mode": "model_rejected"}, {"product_id": None}, {"trace_id": None},
])
def test_strict_product_boundary(change: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """错货、跨店、降级或缺少追踪不能签收。change 为故障 dict，monkeypatch 为替换器。无返回，漏拦截抛 AssertionError。"""
    def provider(*args: object, **kwargs: object) -> httpx.Response:
        """接收合成协议参数和选项，返回含故障的 HTTP 响应，无预期异常。"""
        data = dict(answer="已完成", steps=[], product_id="PARK-03", trace_id="trace-a")
        return httpx.Response(200, json=dict(data, **change))

    monkeypatch.setattr(eval_adapters, "peer", provider)
    actor = Actor("actor", "operator", "shop-a", "合成操作员")
    with pytest.raises(eval_adapters.Unavailable):
        eval_adapters.replay("advisor", actor, "查询", "test-turn", "PARK-03", strict=True)


def test_cancel_between_tiers(client: TestClient, reviewer_client: TestClient, monkeypatch: pytest.MonkeyPatch,
                              session: Session) -> None:
    """验证首档调用时取消，禁止启动次档。两端为 TestClient，monkeypatch 为替换器，session 为 Session。无返回，错误抛 AssertionError。"""
    suite = freeze(client)
    attempts = []

    def provider(*args: object, **options: object) -> httpx.Response:
        """在外呼期间通过独立请求取消评测。入参为协议参数和选项，返回合成 HTTP 应答，失败抛 AssertionError。"""
        attempts.append(options["json"]["model"])
        current = session.scalar(select(EvalRun.id).where(EvalRun.status == "running"))
        assert current
        session.rollback()
        assert reviewer_client.post("/api/runs/" + current + "/cancel").json()["status"] == "cancelled"
        return candidate_response(options)

    monkeypatch.setattr(eval_adapters, "peer", provider)
    body = dict(target="gateway", suite_id=suite["id"], candidate_id="candidate-one", judge="offline")
    assert client.post("/api/runs", json=body).status_code == 409
    assert attempts == ["atlas-lite"] and session.scalar(select(EvalRun.status)) == "cancelled"
    assert eval_adapters.before_call.get() is None


def test_upgrade_keeps_historical_rows() -> None:
    """无参数，在隔离内存库验证增量脚本保留历史记录且与 ORM 列一致。无返回，失败抛数据库或断言异常。"""
    from app.eval_store import EvalCaseRef, EvalSuite

    path = next((Path(__file__).resolve().parents[1] / "versions").glob("f-*/upgrade-business.sql"))
    engine = create_engine("sqlite://")
    try:
        with engine.connect() as connection:
            connection.connection.driver_connection.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TABLE eval_cases (id VARCHAR(40) PRIMARY KEY);
                CREATE TABLE eval_runs (id VARCHAR(40) PRIMARY KEY);
                INSERT INTO eval_cases VALUES ('old-case');
                INSERT INTO eval_runs VALUES ('old-run');
            """ + path.read_text(encoding="utf-8"))
            assert connection.exec_driver_sql("SELECT id FROM eval_cases").scalar() == "old-case"
            assert connection.exec_driver_sql("SELECT id FROM eval_runs").scalar() == "old-run"
            schema = inspect(connection)
            for model in (EvalSuite, EvalControl, EvalCaseRef):
                table = model.__table__
                assert {item["name"] for item in schema.get_columns(table.name)} == set(table.columns.keys())
                assert schema.get_pk_constraint(table.name)["constrained_columns"] == list(table.primary_key.columns.keys())
                assert len(schema.get_foreign_keys(table.name)) == len(table.foreign_keys)
                assert {tuple(item["column_names"]) for item in schema.get_unique_constraints(table.name)} == {
                    tuple(constraint.columns.keys()) for constraint in table.constraints
                    if constraint.__class__.__name__ == "UniqueConstraint"}
    finally:
        engine.dispose()


def test_exact_numeric_and_resolved_counts() -> None:
    """无参数，校验小数点语义和真实模型计数，不返回值，误判或错误计数抛 AssertionError。"""
    from app.eval_engine import offline_judge, statistics

    assert not offline_judge("长度1.5米", "长度15米", "pro", [])["passed"]
    assert not offline_judge("需1 5天", "需15天", "pro", [])["passed"]
    assert offline_judge("附2份", "附两份。", "pro", [])["passed"]
    assert not eval_adapters.candidate_request_id("无效请求号")
    assert eval_adapters.candidate_request_id("chatcmpl-12345678-1234-4555-8123-012345678901")
    calls = [dict(tier=tier, mode="shared", provider_mode="cli", cost_cents=None,
                  model=tier, resolved_model="same", status="ok", passed=tier == "pro")
             for tier in ("lite", "pro")]
    result = [{"assertions": [], "judges": calls}]
    common = statistics(result)
    assert common["paired"] == common["same_model_escalations"] == 1
    assert common["distinct_model_escalations"] == common["distinct_model_disagreements"] == 0
    calls[1]["resolved_model"] = "another"
    distinct = statistics(result)
    assert distinct["distinct_model_escalations"] == distinct["distinct_model_disagreements"] == 1
    assert distinct["same_model_escalations"] == 0 and distinct["unpriced"] == 2
