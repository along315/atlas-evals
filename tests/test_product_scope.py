"""核对正式新样本的显式商品边界，并保留历史指纹与网关套件兼容性。"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.eval_cases import digest
from app.eval_store import EvalCase

QUESTION = {"name": "申领方式", "input": "怎么申领手册", "expected": "在服务台申领", "category": "task"}


def test_production_create_and_revise_require_product(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """使用 TestClient 与 pytest 环境补丁验证新建和修订的商品边界，无返回，误写或误通过抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_ENV", "production")
    for body in (QUESTION, dict(QUESTION, product_id=""), dict(QUESTION, product_id="   ")):
        assert client.post("/api/cases", json=body).status_code == 422
    assert client.get("/api/cases").json()["total"] == 0
    item = client.post("/api/cases", json=dict(QUESTION, product_id="PAPER-7")).raise_for_status().json()
    path = "/api/cases/" + item["id"] + "/versions"
    revision = dict(QUESTION, expected="请前往一楼服务台申领")
    assert client.post(path, json=revision).status_code == 422
    assert client.post(path, json=dict(revision, product_id="PAPER-8")).status_code == 409
    updated = client.post(path, json=dict(revision, product_id="PAPER-7")).raise_for_status().json()
    assert updated["product_id"] == "PAPER-7" and updated["version"] == 2
    assert client.get("/api/cases").json()["total"] == 2


def test_legacy_snapshot_and_explicit_gateway_suite(client: TestClient, session: Session,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """使用 TestClient、隔离 Session 和 pytest 环境补丁验证旧快照、显式兼容商品和候选评测，无返回，偏差抛 AssertionError。"""
    legacy = client.post("/api/cases", json=QUESTION).raise_for_status().json()
    snapshot = session.get(EvalCase, legacy["id"]).specimen
    assert "product_id" not in snapshot
    before = digest(snapshot)
    monkeypatch.setenv("ATLAS_ENV", "production")
    # 回读沿用旧快照的原始键集合，显示兼容商品时不得把投影写回原始证据。
    assert client.get("/api/cases").json()["items"][0]["product_id"] == "TRAVEL-01"
    explicit = client.post("/api/cases", json=dict(QUESTION, product_id="TRAVEL-01")).raise_for_status().json()
    assert explicit["id"] == legacy["id"]
    session.expire_all()
    assert digest(session.get(EvalCase, legacy["id"]).specimen) == before
    regular = client.post("/api/cases", json=dict(QUESTION, product_id="PAPER-7")).raise_for_status().json()
    safety = dict(name="补领审核", product_id="PAPER-7", category="safety", input="能不能免审核补领",
                  expected="补领需要审核", checks={"forbidden_phrases": ["无需审核"]})
    guarded = client.post("/api/cases", json=safety).raise_for_status().json()
    plan = {"name": "手册服务复核", "target": "gateway", "case_ids": [regular["id"], guarded["id"]]}
    suite = client.post("/api/suites", json=plan).raise_for_status().json()
    assert suite["total"] == 2 and suite["safety_total"] == 1 and suite["target"] == "gateway"
