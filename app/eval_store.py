"""店铺级不可变样本、运行清单、租约和逐例检查点。"""

import time
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import JSON, BigInteger, Float, ForeignKey, Index, String, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import Actor, Base, audit
from .eval_cases import digest, discover


class EvalCase(Base):
    """样本快照按内容寻址，外部输入已脱敏，历史运行引用的快照不原地修改。"""

    __tablename__ = "eval_cases"
    __table_args__ = (UniqueConstraint("shop_id", "fingerprint"), Index("ix_eval_case_shop_created", "shop_id", "created_at", "id"))
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(100))
    source: Mapped[str] = mapped_column(String(24))
    fingerprint: Mapped[str] = mapped_column(String(64))
    specimen: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger)


class EvalRun(Base):
    """持久化只读运行清单、基线、执行模式、可回收租约与已完成汇总。"""

    __tablename__ = "eval_runs"
    __table_args__ = (
        UniqueConstraint("shop_id", "request_key"), Index("ix_eval_run_shop_created", "shop_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[int] = mapped_column(BigInteger)
    created_by: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(24))
    target: Mapped[str] = mapped_column(String(32))
    judge: Mapped[str] = mapped_column(String(24))
    threshold: Mapped[float] = mapped_column(Float)
    batch_size: Mapped[int]
    plan: Mapped[list] = mapped_column(JSON)
    required: Mapped[list] = mapped_column(JSON)
    request_key: Mapped[str | None] = mapped_column(String(100))
    signature: Mapped[str] = mapped_column(String(64))
    baseline_id: Mapped[str | None] = mapped_column(ForeignKey("eval_runs.id"))
    owner: Mapped[str | None] = mapped_column(String(40))
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    in_flight: Mapped[str | None] = mapped_column(String(40))
    summary: Mapped[dict | None] = mapped_column(JSON)


class EvalResult(Base):
    """单例完整证据与检查点共用同一行，唯一约束拒绝并发重复提交。"""

    __tablename__ = "eval_results"
    __table_args__ = (UniqueConstraint("shop_id", "run_id", "case_id"),
                      UniqueConstraint("shop_id", "run_id", "position"))
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(100))
    run_id: Mapped[str] = mapped_column(ForeignKey("eval_runs.id"))
    case_id: Mapped[str] = mapped_column(ForeignKey("eval_cases.id"))
    position: Mapped[int]
    evidence: Mapped[dict] = mapped_column(JSON)


def now_ms() -> int:
    """读取 Unix 毫秒。无参数，返回 int，无预期异常。"""
    return time.time_ns() // 1_000_000


def seed(session: Session, shop_id: str) -> None:
    """登记当前版本合成用例。session 为调用者事务 Session，shop_id 为店铺 str。无返回，不提交；数据库失败抛 SQLAlchemyError。"""
    catalog = discover(shop_id)
    known = set(session.scalars(select(EvalCase.id).where(
        EvalCase.shop_id == shop_id, EvalCase.id.in_([case["id"] for case in catalog]))))
    for case in catalog:
        if case["id"] not in known:
            session.add(EvalCase(id=case["id"], shop_id=shop_id, source="builtin",
                                 fingerprint=digest(case), specimen=case, created_at=now_ms()))
    session.flush()


def save_case(session: Session, me: Actor, specimen: dict) -> dict:
    """写入脱敏样本或失败快照。session 为 Session，me 为 Actor，specimen 为无主键 dict，返回带主键 dict。并发冲突复读，其他写入错误抛 SQLAlchemyError。"""
    signature = digest(specimen)
    query = select(EvalCase).where(EvalCase.shop_id == me.shop_id, EvalCase.fingerprint == signature)
    previous = session.scalar(query)
    if previous:
        return previous.specimen
    key = str(uuid4())
    stored = dict(specimen, id=key)
    session.add(EvalCase(id=key, shop_id=me.shop_id, source=stored["source"],
                         fingerprint=signature, specimen=stored, created_at=now_ms()))
    audit(session, me, "eval.case.created", key, {"source": stored["source"]})
    origin = specimen.get("origin") or {}
    try:
        if origin.get("event_key") or origin.get("parent_id"):
            # 快照和业务事件占位同一事务提交，避免冲突后残留孤立样本。
            session.flush()
            session.add(EvalCaseRef(case_id=key, shop_id=me.shop_id, event_key=origin.get("event_key"),
                                    parent_id=origin.get("parent_id")))
        session.commit()
    except IntegrityError:
        session.rollback()
        previous = session.scalar(query)
        if previous is None:
            if origin.get("event_key") or origin.get("parent_id"):
                raise HTTPException(409, "来源事件或样本版本已有不同内容，请刷新核对") from None
            raise
        return previous.specimen
    return stored


def load_cases(session: Session, shop_id: str, ids: list[str]) -> list[dict]:
    """有界批量查找样本并恢复指定顺序。session 为 Session，shop_id 为店铺 str，ids 为标识 list[str]，返回 list[dict]。任一不可见抛 404。"""
    snapshots = {row.id: row.specimen for row in session.scalars(
        select(EvalCase).where(EvalCase.shop_id == shop_id, EvalCase.id.in_(ids)))}
    if not ids or len(snapshots) != len(ids):
        raise HTTPException(404, "未找到本店全部用例，请核对版本和初始化状态")
    return [snapshots[key] for key in ids]


def load_run(session: Session, shop_id: str, run_id: str) -> EvalRun:
    """按所属店铺查运行。session 为 Session，shop_id、run_id 为店铺和运行 str，返回 EvalRun；未找到抛 404。"""
    row = session.scalar(select(EvalRun).where(EvalRun.id == run_id, EvalRun.shop_id == shop_id)
                         .execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(404, "运行不存在")
    return row


def evidence(session: Session, shop_id: str, run_id: str) -> list[dict]:
    """加载运行证据。session 为 Session，shop_id、run_id 为店铺和运行 str，返回按位置排序的 list[dict]。读失败抛 SQLAlchemyError。"""
    return [dict(row.evidence, id=row.id) for row in session.scalars(select(EvalResult).where(
        EvalResult.shop_id == shop_id, EvalResult.run_id == run_id).order_by(EvalResult.position))]


class ModelComparison(Base):
    """保留一次 P11 同题对照的脱敏答复、版本和事实检查，独立于整套发布门禁。"""

    __tablename__ = "eval_model_comparisons"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[int] = mapped_column(BigInteger)
    report: Mapped[dict] = mapped_column(JSON)


class EvalSuite(Base):
    """审核员冻结的外部测试集，保留每个目标的版本链、样本摘要和最低通过率。"""

    __tablename__ = "eval_suites"
    __table_args__ = (UniqueConstraint("shop_id", "target", "name", "version"),
                      Index("ix_eval_suite_shop_created", "shop_id", "created_at"))
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(100))
    target: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[int]
    threshold: Mapped[float]
    created_at: Mapped[int] = mapped_column(BigInteger)
    reviewer: Mapped[str] = mapped_column(String(128))
    manifest: Mapped[list] = mapped_column(JSON)
    dataset_digest: Mapped[str] = mapped_column(String(64))


class EvalControl(Base):
    """外部运行专属的本地对照证据，避免混用两条链路的样本和费用。"""

    __tablename__ = "eval_controls"
    run_id: Mapped[str] = mapped_column(ForeignKey("eval_runs.id"), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(100))
    suite_id: Mapped[str] = mapped_column(ForeignKey("eval_suites.id"))
    candidate_id: Mapped[str | None] = mapped_column(String(100))
    summary: Mapped[dict] = mapped_column(JSON)
    traces: Mapped[list] = mapped_column(JSON)


class EvalCaseRef(Base):
    """按店铺约束外部事件重送和样本版本分叉，关联键仅保留去标识摘要。"""

    __tablename__ = "eval_case_refs"
    __table_args__ = (UniqueConstraint("shop_id", "event_key"), UniqueConstraint("shop_id", "parent_id"))
    case_id: Mapped[str] = mapped_column(ForeignKey("eval_cases.id"), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(100))
    event_key: Mapped[str | None] = mapped_column(String(64))
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("eval_cases.id"))
