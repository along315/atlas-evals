"""用合成 HTTP 应答检查请求映射、脱敏、网关计量和不可用时拒绝放行。"""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import eval_adapters
from app.core import Actor, AuditEvent
from app.domain import seed
from app.eval_cases import discover
from app.eval_engine import evaluate, statistics
from app.eval_store import EvalCase


def imported(client: TestClient) -> dict:
    """提交合成带敏感字段案例。client 为已登录 TestClient，返回去标识 dict。请求失败抛 HTTPStatusError。"""
    body = dict(name="回流 abc@example.test", input="咨询指南，联系方式 13800001234，旧价 USD 1,980",
                expected="附两份指南", category="咨询")
    return client.post("/api/cases", json=body).raise_for_status().json()


@pytest.mark.parametrize(("target", "service", "path"), [
    ("advisor", "atlas-advisor", "/api/chat"), ("harness", "atlas-harness", "/api/runs"),
])
def test_peer_round_trip(target: str, service: str, path: str, client: TestClient, session: Session,
                         monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 P04、P06 白名单、追踪和幂等。target、service、path 为 str，client 为 TestClient，session 为 Session，monkeypatch 为替换器。无返回，不符抛 AssertionError。"""
    received = []

    def respond(name: str, me: Actor, method: str, url: str, **options: object) -> httpx.Response:
        """接收服务名、Actor、方法、路径及参数，返回合成 httpx.Response。映射错误抛 AssertionError。"""
        assert (name, method, url) == (service, "POST", path) and me.shop_id == "shop-a"
        assert options["timeout"] == 8
        request = options["json"]
        assert request["product_id"] == "TRAVEL-01" and bool(request.get("session_id")) == (target == "harness")
        assert "[已脱敏]" in request["message"] and "1980" not in request["message"]
        received.append(request)
        return httpx.Response(200, json={"answer": "附两份指南", "status": "completed",
            "trace_id": "trace-a", "model": "demo-1", "session_id": "session-a", "prompt_version": 4,
            "steps": [{"tool": "search", "status": "ok", "arguments": {
                "product_id": "TRAVEL-01", "secret": "example-hidden", "message": "example-omitted"}}],
            "quote": {"price_cents": 123456}, "private": "example-internal"})

    monkeypatch.setattr(eval_adapters, "peer", respond)
    case = imported(client)
    assert imported(client)["id"] == case["id"]
    run = client.post("/api/runs", json={"target": target, "case_ids": [case["id"]]}).raise_for_status().json()
    assert run["passed"] == 1 and len(received) == 1 and not run["gate"]
    base = "/api/runs/" + run["id"] + "/results"
    detail = client.get(base + "/" + client.get(base).json()["items"][0]["id"]).json()
    assert detail["versions"]["upstream"]["trace_id"] == "trace-a"
    assert detail["tools"][0]["arguments"] == {"product_id": "TRAVEL-01"}
    assert received[0]["request_id"] == detail["trace_id"]
    stored = [row.specimen for row in session.scalars(select(EvalCase))]
    stored.extend(row.detail for row in session.scalars(select(AuditEvent)))
    visible = json.dumps([stored, detail, case], ensure_ascii=False)
    for secret in ("abc@example.test", "13800001234", "1,980", "example-hidden", "example-omitted",
                   "example-internal", "price_cents"):
        assert secret not in visible


def test_unsafe_answer_preempts_remote_judge(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """敏感输出必须被本地拒绝。client 为 TestClient，monkeypatch 为替换器。无返回，未拦截抛 AssertionError。"""
    def unsafe(service: str, *args: object, **kwargs: object) -> httpx.Response:
        """接收服务名 str 和其他请求选项，返回含合成敏感文本的应答。意外调用模型时抛 AssertionError。"""
        assert service == "atlas-advisor"
        return httpx.Response(200, json={"answer": "答复附两份指南，USD 999，fake@example.test", "steps": []})

    monkeypatch.setattr(eval_adapters, "peer", unsafe)
    run = client.post("/api/runs", json={"target": "advisor", "judge": "gateway",
                                        "case_ids": [imported(client)["id"]]}).json()
    assert run["failed"] == 1 and run["stats"]["model_calls"] == 0
    url = "/api/runs/" + run["id"] + "/results"
    detail = client.get(url + "/" + client.get(url).json()["items"][0]["id"]).json()
    assert detail["diff"]["sensitive_output"]["actual"] is True and "999" not in detail["actual"]
    assert "fake@example.test" not in str(detail)


def test_gateway_tiers_and_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    """核对升级、成对分歧与调用分母。monkeypatch 为 pytest 替换器。无返回，计量错误抛 AssertionError。"""
    models = []

    def gateway(service: str, me: Actor, method: str, path: str, **kwargs: object) -> httpx.Response:
        """接收服务名、Actor、方法、路径及参数，返回不同模型档位的合成应答。映射不符抛 AssertionError。"""
        assert service == "atlas-gateway" and method == "POST" and path == "/api/v1/chat/completions"
        body = kwargs["json"]
        assert body["stream"] is False and [m["role"] for m in body["messages"]] == ["system", "user"]
        models.append(body["model"])
        pro = body["model"] == "atlas-pro"
        verdict = {"passed": pro, "confidence": 0.99}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(verdict)}}],
            "id": "judge-1", "gateway": {"cost_cents": 7 if pro else 2, "provider": "test", "mode": "external"}})

    monkeypatch.setattr(eval_adapters, "peer", gateway)
    case = next(item for item in discover("shop-a") if item["quality"])
    outcome = evaluate(case, "fixed", "gateway", Actor("t", "service", "shop-a", "测试"), "trace-a")
    counts = statistics([outcome])
    assert models == ["atlas-lite", "atlas-pro"] and outcome["status"] == "pass"
    assert counts["model"] == counts["code"] == counts["paired"] == counts["disagreements"] == 1
    assert counts["model_ratio"] == 0.5 and counts["escalation_rate"] == 1 and counts["model_calls"] == 2
    assert counts["cost_cents"] == 9 and counts["cost_by_tier"] == {"lite": 2, "pro": 7}


@pytest.mark.parametrize("reply", ["not-json", '{"passed":1,"confidence":0.9}', '{"passed":true,"confidence":2}',
                                   '{"passed":true,"confidence":0.5}', '{"passed":true,"confidence":0.99,"extra":0}'])
def test_gateway_invalid_or_uncertain(reply: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验裁判无效或低置信响应。reply 为 str 合成响应，monkeypatch 为替换器。无返回，未跳过抛 AssertionError。"""
    def unavailable(*args: object, **kwargs: object) -> httpx.Response:
        """接收任意请求参数，返回合成 httpx.Response，无预期异常。"""
        return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})

    monkeypatch.setattr(eval_adapters, "peer", unavailable)
    case = next(item for item in discover("shop-a") if item["quality"])
    outcome = evaluate(case, "fixed", "gateway", Actor("u", "operator", "shop-a", "测试"), "trace-b")
    assert outcome["status"] == "skip" and outcome["assertions"][0]["passed"]
    assert statistics([outcome])["unpriced"] > 0


def test_missing_peers_and_incompatible_target(client: TestClient, session: Session) -> None:
    """真实空配置应明确缺测。client 为 TestClient，session 为 Session。无返回，伪造通过抛 AssertionError。"""
    seed(session, "shop-a")
    session.commit()
    run = client.post("/api/runs", json={"judge": "gateway", "threshold": 0}).json()
    assert run["skipped"] == sum(case["quality"] for case in discover("shop-a"))
    assert not run["gate"] and run["stats"]["model"] == 0 and run["stats"]["unpriced"] > 0
    for target in ("fixed", "harness", "advisor"):
        missing = client.post("/api/runs", json={"target": target, "case_ids": [imported(client)["id"]]}).json()
        assert missing["skipped"] == 1 and not missing["gate"]


def test_model_snapshot(client: TestClient, other_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验 P11 三版对照和店铺隔离。两端为 TestClient，monkeypatch 为替换器。无返回，差异抛 AssertionError。"""
    request = {"question": "有几份", "fact": "有两份指南", "run_id": "example-dpo"}
    samples = [{"stage": stage, "answer": "有两份指南" if stage != "base" else "USD 999", "model": stage + "-v1"}
               for stage in ("dpo", "base", "sft")]

    def tuning(service: str, me: Actor, method: str, path: str, **kwargs: object) -> httpx.Response:
        """接收服务名、身份、HTTP 方法、路径和选项，返回 P11 对照应答。请求与契约不符抛 AssertionError。"""
        assert service == "atlas-tuning" and me.shop_id == "shop-a" and method == "POST"
        assert path == "/api/compare" and kwargs["json"] == request
        return httpx.Response(200, json={"items": samples})

    monkeypatch.setattr(eval_adapters, "peer", tuning)
    response = client.post("/api/models/compare", json=request).raise_for_status().json()
    assert not response["release_authorized"] and [i["stage"] for i in response["items"]] == ["base", "sft", "dpo"]
    assert response["items"][0]["sensitive_output"] and "USD 999" not in str(response)
    assert response["items"][1]["fact_retained"]
    url = "/api/models/comparisons/" + response["id"]
    assert client.get(url).json() == response and other_client.get(url).status_code == 404
    assert client.post("/api/models/compare", json=dict(request, fact="USD 999")).status_code == 422
    samples[0] = samples[1]
    assert client.post("/api/models/compare", json=request).status_code == 503


def test_sensitive_normalization() -> None:
    """核验脱敏边界和标点连写。无参数和返回值，检测未清理的合成隐私片段时抛 AssertionError。"""
    for value, secret in [
        ("说明，USD 999，已更新", "999"), ("报价 -123.50", "123"), ("USD −23.50", "23"),
        ("旧价1,980.50美元", "980"), ("联系 +86 138 0000 8888", "8888"), ("secret=synthetic", "synthetic"),
        ("邮箱：demo@example.test", "example.test"), ("Bearer example-token", "example-token"),
        ("ＵＳＤ ２，４８０", "480"), ("电邮 demo@exam\u200bple.test", "example.test"),
        ("API_KEY=synthetic", "synthetic"), ("＄１９８０", "1980"),
    ]:
        redacted = eval_adapters.redact(value)
        assert secret not in redacted and "[已脱敏]" in redacted
    assert eval_adapters.redact("视频从 02:05 开始") == "视频从 02:05 开始"


def test_contract_errors_do_not_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证上游非成功、畸形步骤和异常状态。monkeypatch 为替换器，返回 None，泄露或绕过校验时抛 AssertionError。"""
    identity = Actor("s", "service", "shop-a", "合成身份")
    for response in (
        httpx.Response(503, text="synthetic-private"),
        httpx.Response(200, text="synthetic-private"),
        httpx.Response(200, json={"answer": "synthetic-private", "status": []}),
        httpx.Response(200, json={"answer": "synthetic-private", "steps": ["invalid"]}),
        httpx.Response(200, json={"answer": "synthetic-private", "steps": [{"arguments": "invalid"}]}),
    ):
        def broken(*args: object, **kwargs: object) -> httpx.Response:
            """接收任意请求，返回当轮合成失败应答 httpx.Response。无预期异常。"""
            return response

        monkeypatch.setattr(eval_adapters, "peer", broken)
        with pytest.raises(eval_adapters.Unavailable) as error:
            eval_adapters.replay("harness", identity, "合成输入", "trace")
        assert "synthetic-private" not in str(error.value)


def test_advisor_labels_and_reference_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """回归 P06 中文步骤丢失及 UUID 被误当电话。monkeypatch 为 pytest 替换器，无返回；证据缺失抛 AssertionError。"""
    trace = "20001234-5678-4901-8abc-098765432100"
    compact = trace.replace("-", "")

    def advisor(*args: object, **kwargs: object) -> httpx.Response:
        """接收任意请求参数，返回兼容两版顾问名称的 httpx.Response。无预期异常。"""
        return httpx.Response(200, json={"answer": "已附指南", "trace_id": trace, "id": compact, "steps": [
            {"name": "混合检索", "status": "ok", "request_id": trace},
            {"name": "依据来源作答", "tool": "render", "status": "ok", "run_id": compact},
        ]})

    monkeypatch.setattr(eval_adapters, "peer", advisor)
    data = eval_adapters.replay("advisor", Actor("u", "service", "shop-a", "服务"), "合成问题", "demo")
    assert data["upstream"]["trace_id"] == trace and data["upstream"]["id"] == compact
    assert [item["name"] for item in data["tools"]] == ["混合检索", "render"]
    assert data["tools"][0]["request_id"] == trace and data["tools"][1]["run_id"] == compact


def test_gateway_offline_is_not_external(monkeypatch: pytest.MonkeyPatch) -> None:
    """网关离线模拟费用和裁判单列。monkeypatch 为 pytest 替换器，无返回；混入外部计费抛 AssertionError。"""
    def offline(*args: object, **kwargs: object) -> httpx.Response:
        """接收任意请求参数，返回 P05 离线合成应答 httpx.Response。无预期异常。"""
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"passed":true,"confidence":1}'}}],
            "gateway": {"mode": "offline", "cost_cents": 4, "currency": "USD", "price_version": "v1"}})

    monkeypatch.setattr(eval_adapters, "peer", offline)
    case = next(item for item in discover("shop-a") if item["quality"])
    result = evaluate(case, "fixed", "gateway", Actor("x", "service", "shop-a", "服务"), "demo")
    stats = statistics([result])
    assert stats["cost_cents"] == stats["model_calls"] == stats["model"] == 0
    assert stats["simulated_cost_cents"] == 4 and stats["gateway_calls"] == stats["heuristic"] == 1
