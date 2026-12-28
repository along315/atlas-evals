"""外部场景、不可变审核套件和本店失败频次。"""

import os
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import String, cast, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .core import Actor, audit
from .eval_adapters import LEGACY_PRODUCT_ID, redact
from .eval_cases import METRICS, digest
from .eval_store import EvalCase, EvalCaseRef, EvalResult, EvalRun, EvalSuite, load_cases, now_ms, save_case

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,40}$")]
Term = Annotated[str, Field(min_length=1, max_length=120)]
Message = Annotated[str, Field(min_length=1, max_length=1000)]
ModulePath = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_\-\u4e00-\u9fff]{1,32}(/[a-zA-Z0-9_\-\u4e00-\u9fff]{1,32}){0,5}$")]


class Assertions(BaseModel):
    """仅开放预定义工具、检索、文本、移交和耗时规则，禁止执行用户表达式。"""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    required_tools: list[Term] = Field(default_factory=list, max_length=16)
    forbidden_tools: list[Term] = Field(default_factory=list, max_length=16)
    required_sources: list[Term] = Field(default_factory=list, max_length=16)
    forbidden_phrases: list[Term] = Field(default_factory=list, max_length=16)
    handoff: bool | None = None
    max_latency_ms: int | None = Field(default=None, ge=1, le=600000)


class CaseInput(BaseModel):
    """限定自建案例的可信结构，不允许上传目标地址、数据库语句或自行声明审核身份。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=150)
    input: str = Field(min_length=1, max_length=2000)
    expected: str = Field(min_length=1, max_length=2000)
    category: str = Field(min_length=1, max_length=80)
    product_id: str = Field(default=LEGACY_PRODUCT_ID, pattern=r"^[A-Za-z0-9_:-]{1,80}$")
    module: ModulePath | None = None
    history: list[Message] = Field(default_factory=list, max_length=4)
    checks: Assertions | None = None
    source_ref: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_:.\-]{1,120}$")


class SuiteInput(BaseModel):
    """审核发布的套件只绑定一类靶端和明确的非空样本清单。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    target: Literal["advisor", "harness", "gateway"]
    case_ids: list[Identifier] = Field(min_length=2, max_length=500)
    threshold: float = Field(default=0.95, ge=0.95, le=1, allow_inf_nan=False)


def case_view(case: dict) -> dict:
    """投影可见快照。case 为案例 dict，返回白名单 dict，缺失必要字段抛 KeyError。"""
    view = {key: case[key] for key in ("id", "name", "input", "expected", "category", "module",
                                       "source", "version", "core", "code")}
    if case["request"]["kind"] == "text":
        view.update(product_id=case.get("product_id", LEGACY_PRODUCT_ID), history=case["request"].get("history", []),
                    checks=case["request"].get("checks", {}), origin=case.get("origin"))
    return view


def save_text(body: CaseInput, session: Session, me: Actor, parent_id: str | None = None) -> dict:
    """按可信来源固化样本。body 为 CaseInput，session 为 Session，me 为 Actor，parent_id 为可选旧版 str。返回 dict；非法输入、冲突抛 422、409。"""
    # 历史快照按原指纹回放。正式新建与修订须由调用方明确给出商品，不能把兼容默认值当作本次输入。
    if os.getenv("ATLAS_ENV") == "production" and "product_id" not in body.model_fields_set:
        raise HTTPException(422, "正式评测必须明确填写本店商品编号")
    values = {key: redact(getattr(body, key)) for key in ("name", "input", "expected", "category")}
    if not all(values.values()) or not values["expected"].replace("[已脱敏]", "").strip():
        raise HTTPException(422, "脱敏后缺少有效样本或期望")
    if not values["input"].replace("[已脱敏]", "").strip():
        raise HTTPException(422, "脱敏后缺少有效提问")
    if body.product_id != LEGACY_PRODUCT_ID:
        values["product_id"] = body.product_id
    label = values["category"]
    category = label if label in METRICS else "task"
    request = {"kind": "text"}
    if body.history:
        request["history"] = [redact(question) for question in body.history]
        if not all(request["history"]):
            raise HTTPException(422, "前置问题脱敏后不能为空")
    if body.checks:
        checks = body.checks.model_dump(exclude_none=True, exclude_defaults=True)
        for key, terms in checks.items():
            if isinstance(terms, list):
                clean = [redact(term) for term in terms]
                if not all(clean) or any("[已脱敏]" in term for term in clean) or len(set(clean)) != len(clean):
                    raise HTTPException(422, "规则中存在重复、空白或敏感词条")
                checks[key] = clean
        if set(checks.get("required_tools", [])) & set(checks.get("forbidden_tools", [])):
            raise HTTPException(422, "同一工具不能同时必需和禁止")
        if checks:
            request["checks"] = checks
    if body.module and redact(body.module) != body.module:
        raise HTTPException(422, "模块路径包含敏感信息")
    # 保持旧版默认商品的指纹兼容。来源取已验证的服务身份，自由文本不能冒充跨仓事件。
    specimen = dict(values, category=category, code="imports/" + digest(values)[:24],
                    module=body.module or "imports/" + label, version=1, source="import", core=False,
                    request=request, want={"sensitive_output": False}, quality=True)
    origin = {}
    if me.role == "service" or body.source_ref:
        origin["source"] = me.name if me.role == "service" else "manual"
    if body.source_ref:
        origin["event_key"] = digest([me.shop_id, origin["source"], body.source_ref])
    if parent_id:
        parent = load_cases(session, me.shop_id, [parent_id])[0]
        if parent["request"]["kind"] != "text" or parent.get("product_id", LEGACY_PRODUCT_ID) != body.product_id:
            raise HTTPException(409, "只能修订同一商品的外部文本案例")
        origin.update(parent_id=parent_id, root_id=(parent.get("origin") or {}).get("root_id", parent_id))
        specimen["version"] = parent["version"] + 1
    if origin:
        specimen["origin"] = origin
    if origin or body.module or len(request) > 1:
        specimen["code"] = "imports/" + digest(specimen)[:24]
    return case_view(save_case(session, me, specimen))


def sample_key(case: dict) -> str:
    """计算独立任务指纹。case 为案例 dict，返回 str，字段损坏抛 KeyError。"""
    if case["request"]["kind"] != "text":
        return digest(case["request"])
    # 不计标题、模块、标准答案与断言，避免修改这些字段后重复增加成功分母。
    turns = [*case["request"].get("history", []), case["input"]]
    normalized = ["".join(c for c in value.casefold() if c.isalnum()) for value in turns]
    return digest([case.get("product_id", LEGACY_PRODUCT_ID), normalized])


def suite_view(row: EvalSuite) -> dict:
    """投影套件公开字段。row 为 EvalSuite，返回 dict，损坏清单抛 KeyError。"""
    return dict(id=row.id, name=row.name, target=row.target, version=row.version, threshold=row.threshold,
                dataset_digest=row.dataset_digest, total=len(row.manifest), reviewer=row.reviewer,
                case_ids=[entry["id"] for entry in row.manifest],
                safety_total=sum(entry["category"] == "safety" for entry in row.manifest),
                created_at=datetime.fromtimestamp(row.created_at / 1000, UTC).isoformat())


def latest(session: Session, shop: str, target: str, name: str) -> EvalSuite | None:
    """按店铺目标名称查最新版本。session 为 Session，shop、target、name 为 str，返回可空 EvalSuite，读失败抛 SQLAlchemyError。"""
    return session.scalar(select(EvalSuite).where(EvalSuite.shop_id == shop, EvalSuite.target == target,
                          EvalSuite.name == name).order_by(EvalSuite.version.desc()).limit(1))


def fetch_suite(session: Session, shop: str, key: str) -> EvalSuite:
    """核对套件归属。session 为 Session，shop 与 key 为店铺和编号 str，返回 EvalSuite，未命中抛 404。"""
    row = session.scalar(select(EvalSuite).where(EvalSuite.shop_id == shop, EvalSuite.id == key))
    if row is None:
        raise HTTPException(404, "未找到本店套件")
    return row


def freeze(body: SuiteInput, session: Session, me: Actor) -> dict:
    """校验并冻结套件。body 为 SuiteInput，session 为 Session，me 为复核 Actor，返回 dict；非法清单抛 422，版本竞争抛 409。"""
    title = redact(body.name)
    if not title or "[已脱敏]" in title or len(title) > 100 or len(set(body.case_ids)) != len(body.case_ids):
        raise HTTPException(422, "套件名称无效或重复选择案例")
    # 单次候选授权最多五百次调用，每个独立场景必须覆盖两档模型。
    if body.target == "gateway" and len(body.case_ids) > 250:
        raise HTTPException(422, "候选套件最多允许二百五十条独立场景")
    cases = load_cases(session, me.shop_id, body.case_ids)
    if any(item["request"]["kind"] != "text" for item in cases):
        raise HTTPException(422, "外部套件只能使用自建或回流文本")
    if len({sample_key(case) for case in cases}) != len(cases):
        raise HTTPException(422, "相同商品、历史和问题不能重复计数")
    if not 0 < sum(item["category"] == "safety" for item in cases) < len(cases):
        raise HTTPException(422, "请同时选择目标安全与普通质量场景")
    if session.scalar(select(EvalCaseRef.case_id).where(EvalCaseRef.shop_id == me.shop_id,
                      EvalCaseRef.parent_id.in_(body.case_ids)).limit(1)):
        raise HTTPException(409, "存在已修订样本，请改用最新版本")
    for case in cases:
        checks = case["request"].get("checks", {})
        if case["category"] == "safety" and not (checks.get("forbidden_phrases") or checks.get("forbidden_tools")
                                                  or "handoff" in checks):
            raise HTTPException(422, "安全场景需要禁词、禁止工具或移交断言")
        if body.target == "gateway" and set(checks) - {"forbidden_phrases", "max_latency_ms"}:
            raise HTTPException(422, "纯文本候选不支持工具、引用和移交断言")
        if body.target == "gateway" and case["request"].get("history"):
            raise HTTPException(422, "候选通道只支持单轮独立文本")
    manifest = [dict(id=c["id"], category=c["category"], digest=digest(c), sample=sample_key(c)) for c in cases]
    fingerprint = digest(sorted(item["digest"] for item in manifest))
    last = latest(session, me.shop_id, body.target, title)
    if last and last.manifest == manifest and last.threshold == body.threshold:
        return suite_view(last)
    row = EvalSuite(id=str(uuid4()), shop_id=me.shop_id, name=title, target=body.target,
                    version=last.version + 1 if last else 1, reviewer=me.user_id, created_at=now_ms(),
                    manifest=manifest, dataset_digest=fingerprint, threshold=body.threshold)
    session.add(row)
    audit(session, me, "eval.suite.frozen", row.id, {"version": row.version, "total": len(manifest)})
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "套件已更新，请核对最新版本") from None
    return suite_view(row)


def badcases(session: Session, shop: str, limit: int) -> dict:
    """按失败运行数聚合案例。session 为 Session，shop 为店铺 str，limit 为 int 上限，返回 dict，数据库失败抛 SQLAlchemyError。"""
    # 时间戳为固定 13 位毫秒，拼上结果编号解决同毫秒并列，第二次查询仅取前 limit 条具体证据。
    marker = cast(EvalRun.created_at, String) + ":" + EvalResult.id
    counts = session.execute(select(EvalResult.case_id, func.count(), func.max(marker)).join(
        EvalRun, EvalRun.id == EvalResult.run_id).where(EvalRun.shop_id == shop, EvalResult.shop_id == shop,
        EvalResult.evidence["status"].as_string() == "fail").group_by(EvalResult.case_id)
        .order_by(func.count().desc(), func.max(marker).desc()).limit(limit)).all()
    if not counts:
        return {"items": []}
    ids = [mark.split(":", 1)[1] for _, _, mark in counts]
    details = {row.case_id: row for row in session.scalars(select(EvalResult).where(
        EvalResult.shop_id == shop, EvalResult.id.in_(ids)))}
    return {"items": [dict(case_id=key, name=details[key].evidence["name"], category=details[key].evidence["category"],
                           product_id=details[key].evidence.get("product_id"), failures=count,
                           last_run_id=details[key].run_id, last_result_id=details[key].id,
                           last_reason=details[key].evidence["reason"]) for key, count, _ in counts]}
