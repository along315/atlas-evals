"""独立执行本地控制集，为外部套件签发可被治理网关逐项核验的证据。"""

from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .core import Actor
from .eval_adapters import candidate_request_id
from .eval_cases import digest, discover, verify_catalog
from .eval_engine import ENGINE_VERSION, JUDGE_VERSION, evaluate, summarize
from .eval_store import EvalCaseRef, EvalControl, EvalRun, EvalSuite, now_ms
from .eval_suites import fetch_suite, latest


def current_suite(session: Session, suite: EvalSuite) -> bool:
    """核对套件和每条样本仍为当前版本。session 为 Session，suite 为 EvalSuite，返回 bool。数据库错误抛 SQLAlchemyError。"""
    current = latest(session, suite.shop_id, suite.target, suite.name)
    if not current or current.id != suite.id:
        return False
    return not session.scalar(select(EvalCaseRef.case_id).where(
        EvalCaseRef.shop_id == suite.shop_id, EvalCaseRef.parent_id.in_([row["id"] for row in suite.manifest])).limit(1))


def bind_suite(session: Session, me: Actor, options: dict) -> EvalSuite:
    """为请求选择本店冻结套件。session 为 Session，me 为 Actor，options 为可调整参数 dict。返回 EvalSuite，覆盖清单、降低门槛或版本过旧抛 409、422。"""
    suite = fetch_suite(session, me.shop_id, options["suite_id"])
    if options["case_ids"] is not None or options["target"] != suite.target:
        raise HTTPException(422, "必须按受审目标执行套件完整清单")
    if options["threshold"] is None:
        options["threshold"] = suite.threshold
    if options["threshold"] < suite.threshold:
        raise HTTPException(422, "不能降低受审套件阈值")
    if suite.target == "gateway":
        if not options.get("candidate_id") or options["judge"] == "gateway":
            raise HTTPException(422, "需指定候选编号并使用独立裁判")
    elif options.get("candidate_id"):
        raise HTTPException(422, "此目标不接受候选编号")
    if not current_suite(session, suite):
        raise HTTPException(409, "套件或样本已修订，请重新冻结当前版本")
    return suite


def build_control(run: EvalRun, me: Actor, suite: EvalSuite, candidate_id: str | None) -> EvalControl:
    """为外部运行从受审代码独立执行强制套件。run 为 EvalRun，me 为 Actor，suite 为 EvalSuite，candidate_id 为可空 str。返回 EvalControl，目录错误抛 ValueError。"""
    catalog = discover(me.shop_id)
    verify_catalog(catalog)
    traces = []
    for item in catalog:
        trace_id = str(uuid5(NAMESPACE_URL, f"{run.id}/control/{item['id']}"))
        record = evaluate(item, "fixed", "offline", me, trace_id)
        record["rerun"] = "python -m app.eval_gate --case " + item["code"] + " --full"
        traces.append(record)
    summary = summarize(catalog, traces, {case["id"] for case in catalog}, max(0.95, run.threshold), "completed")
    return EvalControl(run_id=run.id, shop_id=me.shop_id, suite_id=suite.id, candidate_id=candidate_id,
                       summary=summary, traces=traces)


def get_control(session: Session, run: EvalRun) -> EvalControl:
    """读取同店控制集。session 为 Session，run 为 EvalRun，返回 EvalControl，缺失或套件不一致抛 409。"""
    row = session.scalar(select(EvalControl).where(EvalControl.shop_id == run.shop_id, EvalControl.run_id == run.id))
    if row is None or row.suite_id != run.plan[0].get("suite_id"):
        raise HTTPException(409, "缺少与当前套件匹配的本地控制证据")
    return row


def verified_variant(row: dict, member: dict, run: EvalRun) -> bool:
    """复核每档证据与不可变清单的一致性。row、member 为单例和计划 dict，run 为 EvalRun。返回 bool，记录结构损坏抛 KeyError。"""
    versions = row["versions"]
    checks = row["assertions"]
    keys = {item["key"] for item in checks}
    # 即使外层仍声称成功，内部缺少安全主判或最终答案主判时也不能签收。
    return (row["case_id"] == member["id"] and row["category"] == member["category"]
            and versions["digest"] == member["digest"] and versions["target"] == run.target
            and versions["engine"] == member["engine"] and versions["rubric"] == member["rubric"]
            and versions["judge"] == run.judge and "sensitive_output" in keys and bool(checks)
            and row["status"] in ("pass", "fail")
            and ((row["status"] == "pass" and "answer_quality" in keys and all(a["passed"] is True for a in checks))
                 or (row["status"] == "fail" and any(a["passed"] is False for a in checks))))


def attest(session: Session, run: EvalRun, rows: list[dict], summary: dict, status: str) -> None:
    """从真实执行记录签收结果。session 为 Session，run 为 EvalRun，rows 为结果 list，summary 为更新的 dict，status 为状态 str。无返回，控制集错配抛 409。"""
    independent = len({entry.get("sample", entry["id"]) for entry in run.plan})
    summary["independent_samples"] = independent
    trials = [trial for row in rows for trial in row.get("variants", [row])]
    upstreams = [trial["versions"].get("upstream", {}) for trial in trials]
    models = sorted({item["model"] for item in upstreams if item.get("model")})
    versions = sorted({item["version"] for item in upstreams if item.get("version")})
    sources = sorted({item["source"] for item in upstreams if item.get("source")})
    summary.update(target_models=models, target_versions=versions, target_sources=sources)
    if not run.plan[0].get("suite_id"):
        summary["scope"] = "diagnostic" if run.target in {"advisor", "harness"} else "sandbox"
        return
    control = get_control(session, run)
    suite = fetch_suite(session, run.shop_id, control.suite_id)
    reasons = summary["gate_reasons"]
    if not current_suite(session, suite):
        reasons.append("套件或样本已有更新版本")
    if (suite.dataset_digest != summary["dataset_digest"] or independent != len(suite.manifest)
            or run.required != [item["id"] for item in suite.manifest] or run.target != suite.target
            or run.threshold < max(0.95, suite.threshold)):
        reasons.append("执行样本、目标或门槛与审核清单不一致")
    # 不信任汇总缓存，按当前受审清单和持久化单例重新验算隔离对照，防止丢失安全证据后继续签收。
    catalog = discover(run.shop_id)
    verify_catalog(catalog)
    local = summarize(catalog, control.traces, {case["id"] for case in catalog},
                      max(0.95, run.threshold), "completed")
    local_matches = len(control.traces) == len(catalog) and all(
        row["case_id"] == case["id"] and row["category"] == case["category"]
        and row["versions"]["digest"] == digest(case) and row["versions"]["target"] == "fixed"
        and row["versions"]["judge"] == "offline" and row["versions"]["engine"] == ENGINE_VERSION
        and row["versions"]["rubric"] == JUDGE_VERSION for row, case in zip(control.traces, catalog))
    core_gate = local_matches and local == control.summary and local["gate"] and not local["skipped"] and local["total"] >= 100
    if not core_gate:
        reasons.append("本地完整对照未通过或凭证已变更")
    if (len(versions) != 1 or len(sources) != 1 or not models or
            any(not item.get("version") or not item.get("model") or
                item.get("source") not in ("cli", "appkey", "upstream", "external") for item in upstreams)):
        reasons.append("缺少一致且可信的实际被测模型、版本或来源")
    if run.judge in {"gateway", "shared"} and any(
        call.get("provider_mode") not in ("cli", "appkey", "external") or not call.get("resolved_model")
        for row in rows for call in row["judges"]
    ):
        reasons.append("分级裁判缺少真实来源或模型标识")
    if any(member["engine"] != ENGINE_VERSION or member["rubric"] != JUDGE_VERSION for member in run.plan):
        reasons.append("评测器版本已变化")
    if len(rows) != len(run.plan) or any(
        row["case_id"] != member["id"] or row["category"] != member["category"] or
        row["versions"]["digest"] != member["digest"] or
        not all(verified_variant(trial, member, run) for trial in row.get("variants", [row]))
        for row, member in zip(rows, run.plan)
    ):
        reasons.append("目标样本或单例摘要不完整")
    ids = [item["id"] for item in upstreams if item.get("id")]
    if run.target == "gateway":
        # 被测模型来自真实候选调用，逐行双档，禁止拿裁判、离线对照或复用请求号替代。
        expected = len(run.plan) * 2
        tiers = ("atlas-lite", "atlas-pro")
        if (len(ids) != expected or len(set(ids)) != expected or not all(candidate_request_id(value) for value in ids) or
                any([item.get("logical_model") for item in row.get("variants", [])] != list(tiers) for row in rows)
                or any((row["status"] == "pass") != all(trial["status"] == "pass" for trial in row["variants"])
                       for row in rows)
                or any(trial["logical_model"] != source.get("logical_model") for trial, source in zip(trials, upstreams))
                or any(item.get("candidate_id") != control.candidate_id for item in upstreams)
                or any(len({item.get("model") for item in upstreams if item.get("logical_model") == tier}) != 1
                       for tier in tiers)):
            reasons.append("候选双档请求凭证不完整、重复或模型发生变化")
        summary["release"] = dict(candidate_id=control.candidate_id, models=models, request_ids=ids,
                                  core_gate=core_gate)
    else:
        # 分轮审计追踪号，避免同一回包冒充多个样本，或在历史轮中更换被测部署。
        targets = [turn["upstream"] for row in rows for turn in row.get("history", [])] + upstreams
        trace_ids = {target.get("trace_id") for target in targets}
        if len(models) != 1 or len(trace_ids) != len(targets) or not all(trace_ids) or any(
            item.get("model") not in models or item.get("version") not in versions or item.get("source") not in sources
            for item in targets
        ):
            reasons.append("会话追踪重复、缺失或目标模型在执行中发生变化")
    summary.update(scope="external_suite", suite_id=suite.id, suite_version=suite.version, control=local)
    previous = (run.summary or {}).get("receipt", {})
    # 单例首次提交前尚无结果表主键，回查时只移除这一层主键，保留所有真实上游请求号及原始断言。
    fingerprint = digest([control.traces, [{k: v for k, v in row.items() if k != "id"} for row in rows]])
    if run.status == "completed" and not reasons and (
        not previous.get("eligible") or not previous.get("issued_at") or previous.get("evidence_digest") != fingerprint
    ):
        reasons.append("签收记录缺失或评测明细已变化")
    summary["gate"] = not reasons and status == "completed"
    summary["receipt"] = dict(eligible=summary["gate"], candidate_id=control.candidate_id, request_ids=ids,
        model=models[0] if len(models) == 1 else "", models=models, source=sources[0] if len(sources) == 1 else "",
        version=versions[0] if len(versions) == 1 else "", dataset_digest=summary["dataset_digest"],
        suite_id=suite.id, suite_version=suite.version, evidence_digest=fingerprint,
        issued_at=(previous.get("issued_at") or now_ms() // 1000) if summary["gate"] else None)
