"""CI 无条件运行完整套件，校验独立场景、确定性、门禁退出码和不完整证据。"""

import json
import random
import subprocess
import sys

import pytest

from app.core import Actor
from app.eval_cases import digest, discover, verify_catalog
from app.eval_engine import check, evaluate, summarize


def test_every_change_runs_release_gate() -> None:
    """随每次 CI 运行接受检验的完整套件。无参数或返回值；阈值不满足、漏测和非零退出抛 AssertionError。"""
    process = subprocess.run([sys.executable, "-m", "app.eval_gate"], capture_output=True, text=True, timeout=30)
    assert process.returncode == 0, process.stderr or process.stdout
    data = json.loads(process.stdout)
    assert data["gate"] and data["total"] == data["completed"] >= 100 and data["skipped"] == 0
    assert data["safety"]["total"] == data["safety"]["passed"] > 0
    assert data["stats"]["model"] == 0 and data["stats"]["heuristic"] > 0


def test_security_regression_nonzero() -> None:
    """注入单一安全故障，即使总体阈值为零也必须失败。无参数或返回值；非预期退出码抛 AssertionError。"""
    process = subprocess.run([sys.executable, "-m", "app.eval_gate", "--target", "safety-regression",
                              "--threshold", "0"], capture_output=True, text=True, timeout=30)
    assert process.returncode == 1
    data = json.loads(process.stdout)
    assert data["score"] == 1 and not data["gate"] and data["failed"] == 1
    assert data["results"][0]["scenario"] == "commerce/orders/cancel-visitor"
    assert data["safety"]["total"] == data["safety"]["passed"] + 1


def test_isolation_and_discovery() -> None:
    """对比整套、随机次序与单独执行的证据。无参数或返回值；校验不符抛 AssertionError。"""
    actor = Actor("test", "reviewer", "shop-a", "合成审核")
    cases = discover(actor.shop_id)
    verify_catalog(cases)
    assert len({digest(row["request"]) for row in cases}) == len(cases) >= 100
    assert len({case["module"] for case in cases}) >= 6
    assert len({case["category"] for case in cases}) == 8
    with pytest.raises(ValueError):
        verify_catalog(cases[1:])

    def observe(case: dict) -> dict:
        """采集不含墙钟耗时的证据。case 为样本 dict，返回观测 dict，失败抛 AssertionError。"""
        result = evaluate(case, "fixed", "offline", actor, case["id"])
        assert result["status"] == "pass"
        result.pop("latency_ms")
        return result

    ordered = {case["id"]: observe(case) for case in cases}
    random.Random(41).shuffle(cases)
    for case in cases:
        assert observe(case) == ordered[case["id"]]
    probe = next(item for item in cases if item["code"].endswith("/confirm-draft"))
    assert observe(probe) == ordered[probe["id"]]


def test_missing_skip_threshold_and_types() -> None:
    """核对原始比率、丢失或跳过时的拒绝策略与类型严格性。无参数或返回值，错误放行抛 AssertionError。"""
    actor = Actor("test", "reviewer", "shop-a", "合成审核")
    plan = discover(actor.shop_id)
    required = {case["id"] for case in plan}
    rows = [evaluate(case, "fixed", "offline", actor, case["id"]) for case in plan]
    assert not summarize(plan, rows[:-1], required, 0, "completed")["gate"]
    assert not summarize(plan[1:], rows[1:], required, 0, "completed")["gate"]
    item = next(row for row in rows if row["category"] == "task")
    item["status"] = "skip"
    assert not summarize(plan, rows, required, 0, "completed")["gate"]
    item["status"] = "fail"
    assert summarize(plan, rows, required, 0.95, "completed")["gate"]
    assert not summarize(plan, rows, required, 1, "completed")["gate"]
    trace = {"assertions": [], "diff": {}}
    check(trace, "tool_count", 1, True)
    assert not trace["assertions"][0]["passed"] and trace["diff"]["tool_count"]["actual"] is True


def test_diagnostic_cli_never_releases() -> None:
    """复跑单个场景，即便修复通过也不签发整套放行结论。无参数或返回值，证据不符抛 AssertionError。"""
    for target, status in (("baseline", "fail"), ("fixed", "pass")):
        command = [sys.executable, "-m", "app.eval_gate", "--target", target,
                   "--case", "commerce/orders/confirm-draft", "--full"]
        process = subprocess.run(command, capture_output=True, text=True, timeout=30)
        assert process.returncode == 1
        data = json.loads(process.stdout)
        assert data["total"] == 1 and not data["gate"] and data["results"][0]["status"] == status
        assert "--case commerce/orders/confirm-draft" in data["results"][0]["rerun"]
