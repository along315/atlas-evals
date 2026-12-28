"""分批执行与租约接管。不同进程通过数据库原子条件竞争，远程调用期间不占用事务。"""

import logging
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .core import Actor, audit
from .eval_cases import digest, discover, verify_catalog
from .eval_engine import ENGINE_VERSION, JUDGE_VERSION, evaluate, summarize
from .eval_store import EvalResult, EvalRun, evidence, load_cases, load_run, now_ms

LOGGER = logging.getLogger(__name__)
# 一条评测可能包含两次 60 秒的模型判定，锁需覆盖整条记录的最大调用窗口。
LEASE_MS = 180_000


def comparison(session: Session, run: EvalRun, rows: list[dict], score: float) -> dict | None:
    """比较同一清单下的终态结果。session 为 Session，run 为 EvalRun，rows 为结果 list，score 为 float 当前分。返回可空 dict；无权读取抛 404。"""
    if not run.baseline_id or len(rows) != len(run.plan):
        return None
    base = load_run(session, run.shop_id, run.baseline_id)
    previous = {item["case_id"]: item["status"] for item in evidence(session, run.shop_id, base.id)}
    # 缺测不计作修复，单列未知状态，防止裁判恢复误报质量提升。
    return dict(delta=round(score - base.summary["score"], 6),
                regressions=[r["case_id"] for r in rows if previous.get(r["case_id"]) == "pass" and r["status"] == "fail"],
                improvements=[r["case_id"] for r in rows if previous.get(r["case_id"]) == "fail" and r["status"] == "pass"],
                unknown=[r["case_id"] for r in rows if "skip" in {previous.get(r["case_id"]), r["status"]}])


def report(session: Session, run: EvalRun) -> dict:
    """生成当前报告，失联运行可继续。session 为 Session，run 为 EvalRun，返回汇总 dict，读取异常抛 SQLAlchemyError。"""
    status = run.status
    if status == "running" and run.lease_until <= now_ms():
        status = "paused"
    summary = run.summary
    if not summary:
        rows = evidence(session, run.shop_id, run.id)
        summary = summarize(run.plan, rows, set(run.required), run.threshold, status)
        summary["comparison"] = comparison(session, run, rows, summary["score"])
    return dict(id=run.id, target=run.target, judge=run.judge, status=status, threshold=run.threshold,
                baseline_id=run.baseline_id, batch_size=run.batch_size, created_by=run.created_by,
                created_at=datetime.fromtimestamp(run.created_at / 1000, UTC).isoformat(), **summary)


def create_run(session: Session, me: Actor, options: dict, request_key: str | None) -> dict:
    """冻结清单并执行首批。session 为 Session，me 为 Actor，options 为已校验参数 dict，request_key 为可选幂等 str，返回报告 dict。重复键异参或基线不匹配抛 409。"""
    signature = digest(options)
    query = select(EvalRun).where(EvalRun.shop_id == me.shop_id, EvalRun.request_key == request_key)
    if request_key and (existing := session.scalar(query)):
        if signature != existing.signature:
            raise HTTPException(409, "幂等键已被其他参数使用")
        return report(session, existing)
    catalog = discover(me.shop_id)
    verify_catalog(catalog)
    required = [item["id"] for item in catalog]
    ids = options["case_ids"] if options["case_ids"] is not None else required
    cases = load_cases(session, me.shop_id, ids)
    plan = [dict(id=case["id"], category=case["category"], digest=digest(case),
                 engine=ENGINE_VERSION, rubric=JUDGE_VERSION) for case in cases]
    if options["baseline_id"]:
        baseline = load_run(session, me.shop_id, options["baseline_id"])
        if baseline.status != "completed" or {r["digest"] for r in baseline.plan} != {r["digest"] for r in plan}:
            raise HTTPException(409, "基线须已完成，且用例集合和样本版本一致")
    run = EvalRun(id=str(uuid4()), shop_id=me.shop_id, created_at=now_ms(), created_by=me.user_id,
                  status="paused", plan=plan, required=required, signature=signature, request_key=request_key,
                  target=options["target"], judge=options["judge"], threshold=options["threshold"],
                  batch_size=options["batch_size"] or len(plan), baseline_id=options["baseline_id"])
    session.add(run)
    audit(session, me, "eval.run.created", run.id, {"target": run.target, "count": len(plan), "judge": run.judge})
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        if not request_key or not (existing := session.scalar(query)):
            raise
        if existing.signature != signature:
            raise HTTPException(409, "幂等键已被其他参数使用") from None
        return report(session, existing)
    return advance(session, me, run.id)


def fenced_update(session: Session, shop_id: str, run_id: str, owner: str, **fields: object) -> None:
    """以未过期租约保护结果提交边界。session 为 Session，shop_id、run_id、owner 为店铺、运行及所有者 str，fields 为变更。无返回，失去租约抛 409。"""
    if fields.get("status") in {"paused", "completed"}:
        fields["owner"] = None
    changed = session.execute(update(EvalRun).where(
        EvalRun.shop_id == shop_id, EvalRun.id == run_id, EvalRun.status == "running",
        EvalRun.owner == owner, EvalRun.lease_until > now_ms()).values(**fields)
        .execution_options(synchronize_session=False)).rowcount
    if changed != 1:
        session.rollback()
        raise HTTPException(409, "运行已取消或租约失效，未提交本次结果")


def advance(session: Session, me: Actor, run_id: str) -> dict:
    """原子领取、执行并提交逐例检查点。session 为 Session，me 为 Actor，run_id 为运行 str，返回报告 dict。无权限资源抛 404，占用抛 409，内部中断抛 503。"""
    owner = str(uuid4())
    instant = now_ms()
    acquired = session.execute(update(EvalRun).where(
        EvalRun.shop_id == me.shop_id, EvalRun.id == run_id,
        or_(EvalRun.status == "paused", and_(EvalRun.status == "running", EvalRun.lease_until <= instant)))
        .values(owner=owner, status="running", lease_until=instant + LEASE_MS, summary=None)
        .execution_options(synchronize_session=False)).rowcount
    if not acquired:
        session.rollback()
        load_run(session, me.shop_id, run_id)
        raise HTTPException(409, "运行已结束或正由其他执行者处理")
    run = load_run(session, me.shop_id, run_id)
    rows = evidence(session, me.shop_id, run.id)
    done = {row["case_id"] for row in rows}
    pending = [(i, member) for i, member in enumerate(run.plan) if member["id"] not in done][:run.batch_size]
    cases = load_cases(session, me.shop_id, [member["id"] for _, member in pending]) if pending else []
    for (_, member), case in zip(pending, cases, strict=True):
        if member["digest"] != digest(case) or member["engine"] != ENGINE_VERSION or member["rubric"] != JUDGE_VERSION:
            session.rollback()
            raise HTTPException(409, "样本或执行组件版本不一致，请按原版本恢复")
    audit(session, me, "eval.run.claimed", run.id, {"checkpoint": len(rows), "batch": len(cases)})
    session.commit()
    try:
        for (position, member), case in zip(pending, cases, strict=True):
            # 在潜在计费请求前持久化意图，崩溃后无法确认是否已扣费时禁止补发。
            interrupted = run.in_flight == member["id"]
            if run.judge in {"gateway", "shared"} and case["quality"] and not interrupted:
                fenced_update(session, me.shop_id, run_id, owner,
                              in_flight=member["id"], lease_until=now_ms() + LEASE_MS)
                session.commit()
            trace_id = str(uuid5(NAMESPACE_URL, f"{run_id}/{case['id']}"))
            result = evaluate(case, run.target, run.judge, me, trace_id, interrupted=interrupted)
            fenced_update(session, me.shop_id, run_id, owner, lease_until=now_ms() + LEASE_MS, in_flight=None)
            session.add(EvalResult(id=str(uuid4()), shop_id=me.shop_id, run_id=run.id, case_id=case["id"],
                                   position=position, evidence=result))
            session.commit()
            rows.append(result)
        status = "completed" if len(rows) == len(run.plan) else "paused"
        summary = summarize(run.plan, rows, set(run.required), run.threshold, status)
        summary["comparison"] = comparison(session, run, rows, summary["score"])
        fenced_update(session, me.shop_id, run.id, owner, status=status, summary=summary, lease_until=0)
        audit(session, me, "eval.run." + status, run.id, {"completed": len(rows), "gate": summary["gate"]})
        session.commit()
        LOGGER.info("评测批次结束 run=%s status=%s completed=%d", run.id, status, len(rows))
        return report(session, load_run(session, me.shop_id, run.id))
    except HTTPException:
        session.rollback()
        raise
    except Exception as error:
        # 不在错误日志中输出第三方原文、SQL 参数或请求文本，保留可关联的故障类别。
        session.rollback()
        LOGGER.error("评测意外中断 run=%s type=%s", run_id, type(error).__name__)
        fenced_update(session, me.shop_id, run_id, owner, status="paused", lease_until=0)
        audit(session, me, "eval.run.interrupted", run_id, {"error_type": type(error).__name__})
        session.commit()
        raise HTTPException(503, "评测中断，已保存完成项，可继续运行") from error
