"""评测 HTTP 入口。所有读写从认证身份取得店铺，禁止提交任意脚本、SQL 或目标地址。"""

from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import llm
from .core import Actor, audit, db, require
from .eval_adapters import LEGACY_PRODUCT_ID, Unavailable, compare_models, redact
from .eval_cases import LAYERS, METRICS, discover, verify_catalog
from .eval_scheduler import advance, create_run, report
from .eval_suites import (CaseInput, Identifier, ModulePath, SuiteInput, badcases, case_view, freeze, save_text, suite_view)
from .eval_store import (EvalCase, EvalControl, EvalResult, EvalRun, EvalSuite, ModelComparison, evidence, load_cases, load_run,
                         now_ms, save_case, seed)

__all__ = ["router", "seed"]
router = APIRouter()
Evaluator = Annotated[Actor, Depends(require("operator", "reviewer", "service"))]
Database = Annotated[Session, Depends(db)]


def default_judge() -> str:
    """读取本实例默认裁判，无参数，返回 str 模式，配置错误抛 ModelError。"""
    return "offline" if llm.mode() == "offline" else "shared"


class RunInput(BaseModel):
    """限制可用靶端、判定方式、阈值与每批请求上界。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    target: Literal["fixed", "baseline", "safety-regression", "harness", "advisor", "gateway"] = "fixed"
    judge: Literal["offline", "gateway", "shared"] = Field(default_factory=default_judge)
    threshold: float = Field(default=0.95, ge=0, le=1, allow_inf_nan=False)
    case_ids: list[Identifier] | None = Field(default=None, min_length=1, max_length=500)
    baseline_id: Identifier | None = None
    suite_id: Identifier | None = None
    candidate_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,100}$")
    batch_size: int | None = Field(default=None, ge=1, le=500)

    @field_validator("case_ids")
    @classmethod
    def unique_cases(cls, values: list[str] | None) -> list[str] | None:
        """验证计划不重复。cls 为模型类，values 为可选 list[str] 标识，返回原列表或 None；重复抛 ValueError。"""
        if values and len(values) != len(set(values)):
            raise ValueError("用例不能重复")
        return values


@router.get("/metrics")
def metrics(me: Evaluator) -> dict:
    """读取评测指标。me 为已授权 Actor，返回五层和指标 dict；鉴权失败抛 403。"""
    return dict(layers=LAYERS, items=[
        dict(key=key, label=label, formula=f"{criterion}的用例数 / 本维度计划数", denominator=f"本次计划中全部{label}用例，含缺测",
             example=example, reason=reason, threshold=threshold, safety=key == "safety")
        for key, (label, criterion, example, reason, threshold) in METRICS.items()])


@router.get("/cases")
def cases(session: Database, me: Evaluator, source: Literal["builtin", "import", "feedback"] | None = None,
          module: ModulePath | None = None, limit: int = Query(500, ge=1, le=500),
          offset: int = Query(0, ge=0)) -> dict:
    """分页读取用例。session 为 Session，me 为 Actor，source、module 为可选来源和模块路径 str，limit、offset 为 int 页大小和偏移，返回列表 dict，读失败抛 SQLAlchemyError。"""
    # 已替代的内置样本仍可通过历史运行读取，但不和当前发行版混在一起计数。
    current = [item["id"] for item in discover(me.shop_id)]
    scope = (EvalCase.shop_id == me.shop_id) & or_(EvalCase.source != "builtin", EvalCase.id.in_(current))
    if source:
        scope &= EvalCase.source == source
    if module:
        path = EvalCase.specimen["module"].as_string()
        scope &= or_(path == module, path.startswith(module + "/", autoescape=True))
    rows = session.scalars(select(EvalCase).where(scope).order_by(
        EvalCase.created_at.desc(), EvalCase.id).offset(offset).limit(limit))
    return dict(items=[case_view(row.specimen) for row in rows],
                total=session.scalar(select(func.count()).select_from(EvalCase).where(scope)))


@router.post("/catalog/sync")
def sync_catalog(session: Database, me: Actor = Depends(require())) -> dict:
    """管理员给已有店铺追加受审样本版本。session 为 Session，me 为 Actor，返回当前清单数量 dict。并发写冲突抛 409，未授权抛 403。"""
    current = discover(me.shop_id)
    verify_catalog(current)
    try:
        seed(session, me.shop_id)
        audit(session, me, "eval.catalog.synced", me.shop_id, {"total": len(current)})
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(409, "用例版本同步冲突，请刷新后重试") from error
    return {"total": len(current)}


@router.post("/cases")
def import_case(body: CaseInput, session: Database, me: Evaluator) -> dict:
    """脱敏后按内容幂等入库。body 为 CaseInput，session 为 Session，me 为 Actor，返回样本 dict；无有效文本抛 422。"""
    return save_text(body, session, me)


@router.post("/cases/{case_id}/versions")
def revise_case(case_id: str, body: CaseInput, session: Database, me: Evaluator) -> dict:
    """固化修订版。case_id 为原编号 str，body 为 CaseInput，session 为 Session，me 为 Actor。返回 dict；无权或冲突抛 404、409。"""
    return save_text(body, session, me, case_id)


@router.get("/suites")
def suites(session: Database, me: Evaluator, limit: int = Query(100, ge=1, le=500),
           offset: int = Query(0, ge=0)) -> dict:
    """读取外部套件。session 为 Session，me 为 Actor，limit 和 offset 为页长和偏移 int。返回 dict，读取失败抛 SQLAlchemyError。"""
    rows = session.scalars(select(EvalSuite).where(EvalSuite.shop_id == me.shop_id)
                           .order_by(EvalSuite.created_at.desc(), EvalSuite.id).offset(offset).limit(limit))
    return {"items": [suite_view(row) for row in rows]}


@router.post("/suites")
def publish_suite(body: SuiteInput, session: Database, me: Actor = Depends(require("reviewer"))) -> dict:
    """审核冻结外部任务。body 为 SuiteInput，session 为 Session，me 为审核 Actor。返回 dict，非法清单抛 422，竞争抛 409。"""
    return freeze(body, session, me)


@router.get("/badcases")
def list_failures(session: Database, me: Evaluator, limit: int = Query(50, ge=1, le=200)) -> dict:
    """读取本店高频失败。session 为 Session，me 为 Actor，limit 为 int 上限，返回 dict，数据库失败抛 SQLAlchemyError。"""
    return badcases(session, me.shop_id, limit)


@router.get("/runs/{run_id}/control")
def local_control(run_id: str, session: Database, me: Evaluator) -> dict:
    """回查本地强制对照。run_id 为外部运行编号 str，session 为 Session，me 为 Actor，返回 dict，缺失抛 404。"""
    row = session.scalar(select(EvalControl).where(EvalControl.shop_id == me.shop_id, EvalControl.run_id == run_id))
    if row is None:
        raise HTTPException(404, "本店未找到此对照记录")
    return {"summary": row.summary, "items": row.traces}


@router.post("/runs")
def run_cases(body: RunInput, session: Database, me: Evaluator,
              idempotency_key: str | None = Header(None, min_length=1, max_length=100,
                                                   pattern=r"^[a-zA-Z0-9._:-]+$")) -> dict:
    """按计划创建评测。body 为 RunInput，session 为 Session，me 为 Actor，idempotency_key 为可选 str 请求标识，返回报告 dict；非法或冲突抛 404、409 或 422。"""
    options = body.model_dump(exclude_none=False)
    if not body.suite_id:
        if body.target == "gateway" or body.candidate_id:
            raise HTTPException(422, "候选运行必须使用已冻结的套件")
        # 保留升级前幂等签名，禁止旧请求在升级后重复执行。
        options.pop("suite_id")
        options.pop("candidate_id")
    elif "threshold" not in body.model_fields_set:
        options["threshold"] = None
    return create_run(session, me, options, idempotency_key)


@router.get("/runs")
def runs(session: Database, me: Evaluator, limit: int = Query(50, ge=1, le=100),
         offset: int = Query(0, ge=0)) -> dict:
    """倒序查看运行。session 为 Session，me 为 Actor，limit、offset 为 int 页大小与偏移。返回 dict；读取失败抛 SQLAlchemyError。"""
    rows = session.scalars(select(EvalRun).where(EvalRun.shop_id == me.shop_id)
                           .order_by(EvalRun.created_at.desc(), EvalRun.id).offset(offset).limit(limit))
    return {"items": [report(session, run) for run in rows]}


@router.get("/runs/{run_id}")
def run_details(run_id: str, session: Database, me: Evaluator) -> dict:
    """读取单次汇总。run_id 为 str 运行编号，session 为 Session，me 为 Actor，返回 dict，不存在抛 404。"""
    return report(session, load_run(session, me.shop_id, run_id))


@router.post("/runs/{run_id}/resume")
def resume(run_id: str, session: Database, me: Evaluator) -> dict:
    """继续执行剩余项。run_id 为运行 str，session 为 Session，me 为 Actor，返回 dict；不存在或占用抛 404、409。"""
    return advance(session, me, run_id)


@router.post("/runs/{run_id}/cancel")
def cancel(run_id: str, session: Database, me: Evaluator) -> dict:
    """撤销运行租约并保留已完成证据。run_id 为运行 str，session 为 Session，me 为 Actor，返回 dict；不可见抛 404，已完成抛 409。"""
    changed = session.execute(update(EvalRun).where(EvalRun.shop_id == me.shop_id, EvalRun.id == run_id,
        EvalRun.status.in_(("running", "paused"))).values(status="cancelled", owner=None, lease_until=0, summary=None)
        .execution_options(synchronize_session=False)).rowcount
    if changed:
        audit(session, me, "eval.run.cancelled", run_id)
        session.commit()
    else:
        session.rollback()
    run = load_run(session, me.shop_id, run_id)
    if run.status != "cancelled":
        raise HTTPException(409, "已完成的运行不能取消")
    return report(session, run)


@router.get("/runs/{run_id}/results")
def results(run_id: str, session: Database, me: Evaluator) -> dict:
    """按执行计划顺序读取结果摘要。run_id 为 str，session 为 Session，me 为 Actor，返回 dict；运行不存在抛 404。"""
    load_run(session, me.shop_id, run_id)
    fields = ("id", "case_id", "name", "category", "status", "reason", "trace_id", "latency_ms")
    return {"items": [{key: row[key] for key in fields} for row in evidence(session, me.shop_id, run_id)]}


@router.get("/runs/{run_id}/results/{result_id}")
def result_detail(run_id: str, result_id: str, session: Database, me: Evaluator) -> dict:
    """按运行和结果编号核对归属。run_id、result_id 为 str，session 为 Session，me 为 Actor，返回完整证据 dict；跨店或错配抛 404。"""
    row = session.scalar(select(EvalResult).where(EvalResult.shop_id == me.shop_id, EvalResult.run_id == run_id,
                                                 EvalResult.id == result_id))
    if row is None:
        raise HTTPException(404, "结果不存在")
    detail = dict(row.evidence, id=row.id)
    if detail.get("fixture", {}).get("kind") == "text":
        detail.setdefault("product_id", LEGACY_PRODUCT_ID)
    return detail


@router.post("/runs/{run_id}/results/{result_id}/feedback")
def feedback(run_id: str, result_id: str, session: Database, me: Evaluator) -> dict:
    """固化失败样本并保留原断言。run_id、result_id 为 str，session 为 Session，me 为 Actor，返回新样本 dict；结果不存在或非失败抛 404、409。"""
    row = result_detail(run_id, result_id, session, me)
    if row["status"] != "fail":
        raise HTTPException(409, "只能固化已判失败的用例")
    case = load_cases(session, me.shop_id, [row["case_id"]])[0]
    # 保留原始判定依据，严禁把失败回答回写成标准答案。新样本不能替代必测清单成员。
    copy = dict(case, name="回归 · " + case["name"][:140], source="feedback", core=False,
                code="feedback/" + result_id, origin={"run_id": run_id, "result_id": result_id, "case_id": row["case_id"]})
    copy.pop("id")
    return case_view(save_case(session, me, copy))


class ComparisonInput(BaseModel):
    """P11 同题对照只接收店内运行标识、合成问题和无金额事实。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    run_id: Identifier
    question: str = Field(min_length=1, max_length=500)
    fact: str = Field(min_length=1, max_length=500)


@router.post("/models/compare")
def model_comparison(body: ComparisonInput, session: Database, me: Evaluator) -> dict:
    """持久化 P11 三版原文保留诊断。body 为 ComparisonInput，session 为 Session，me 为 Actor，返回 dict；含敏感信息抛 422，外部异常抛 503。"""
    payload = body.model_dump()
    for key in ("fact", "question"):
        payload[key] = redact(payload[key])
        if not payload[key] or "[已脱敏]" in payload[key]:
            raise HTTPException(422, "请使用不含联系方式、密钥或报价的合成文本")
    try:
        records = compare_models(me, payload)
    except Unavailable as error:
        raise HTTPException(503, str(error)) from error
    comparison_id = str(uuid4())
    document = dict(payload, id=comparison_id, items=records, mode="fact-retention", release_authorized=False)
    session.add(ModelComparison(id=comparison_id, shop_id=me.shop_id, created_at=now_ms(), report=document))
    audit(session, me, "eval.models.compared", comparison_id, {"stages": len(records)})
    session.commit()
    return document


@router.get("/models/comparisons/{comparison_id}")
def read_comparison(comparison_id: str, session: Database, me: Evaluator) -> dict:
    """读取已保存模型对照。comparison_id 为 str 编号，session 为 Session，me 为 Actor。返回 dict，不可见抛 404。"""
    row = session.scalar(select(ModelComparison).where(
        ModelComparison.id == comparison_id, ModelComparison.shop_id == me.shop_id))
    if not row:
        raise HTTPException(404, "模型对照不存在")
    return row.report
