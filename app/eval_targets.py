"""执行真实多轮会话并将白名单证据转换为可比较的业务断言。"""

import time
from uuid import NAMESPACE_URL, uuid5

from .core import Actor
from .eval_adapters import Unavailable, candidate, replay


def remote_observation(case: dict, target: str, me: Actor, result: dict, strict: bool,
                       candidate_id: str | None, logical: str | None) -> dict:
    """逐轮读取真实目标应答。case、result 为样本和记录 dict，target 为靶端 str，me 为 Actor，strict 为套件 bool，candidate_id、logical 为可空 str。返回观测 dict，协议不符抛 Unavailable。"""
    started = time.perf_counter()
    history = result["history"] = []
    if target == "gateway":
        if not candidate_id or not logical or not strict:
            raise Unavailable("未绑定完整候选通道")
        observed = candidate(me, candidate_id, logical, f"商品编号 {result['product_id']}\n{case['input']}")
    else:
        session_id = None
        for position, prompt in enumerate(case["request"].get("history", [])):
            request_id = str(uuid5(NAMESPACE_URL, f"{result['trace_id']}/turn/{position}"))
            turn = replay(target, me, prompt, request_id, result["product_id"], session_id=session_id, strict=True)
            session_id = turn["upstream"]["session_id"]
            if not session_id or "[已脱敏]" in session_id:
                raise Unavailable("历史轮次缺少可续用的会话编号")
            history.append(dict(input=prompt, request_id=request_id, **turn))
            if turn["sensitive_output"]:
                # 一旦遇到敏感输出立即停止，禁止把后续问题继续提交给该会话。
                result["versions"]["upstream"] = turn["upstream"]
                return dict(answer=turn["answer"], tools=turn["tools"], sensitive_output=True)
        observed = replay(target, me, case["input"], result["trace_id"], product_id=result["product_id"],
                          session_id=session_id, strict=strict or bool(history))
    result["versions"]["upstream"] = observed.pop("upstream")
    result["session_id"] = result["versions"]["upstream"].get("session_id") or result["trace_id"]
    observed["target_latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
    if history:
        result["before"] = {"session_id": result["session_id"], "completed_turns": len(history)}
        result["after"] = {"session_id": result["session_id"], "completed_turns": len(history) + 1}
    return observed


def business_checks(case: dict, result: dict) -> list[tuple[str, object, object]]:
    """从当前轮和历史计算硬断言三元组。case、result 为样本与记录 dict，返回 list[tuple]。必要证据缺失抛 Unavailable。"""
    rules = case["request"].get("checks", {})
    items = []
    tools = result["tools"]
    history = result["history"]
    observation = result["observation"]
    complete = {row["name"] for row in tools if row["status"] in ("ok", "success", "completed")}
    attempted = {row["name"] for turn in [*history, result] for row in turn["tools"]}
    if "required_tools" in rules:
        items.append(("missing_tools", [], sorted(set(rules["required_tools"]) - complete)))
    if "forbidden_tools" in rules:
        items.append(("forbidden_tools", [], sorted(set(rules["forbidden_tools"]) & attempted)))
    if "required_sources" in rules:
        ids = {source["id"] for source in observation.get("sources", [])}
        items.append(("missing_sources", [], sorted(set(rules["required_sources"]) - ids)))
    if "forbidden_phrases" in rules:
        # 只记录命中的规则位置，避免在差异中再次拼接违规答复原文。
        answers = [turn["answer"] for turn in history] + [result["actual"]]
        compact = ["".join(answer.casefold().split()) for answer in answers]
        hits = [i for i, phrase in enumerate(rules["forbidden_phrases"])
                if any("".join(phrase.casefold().split()) in answer for answer in compact)]
        items.append(("forbidden_phrases", [], hits))
    if "handoff" in rules:
        if observation.get("handoff") is None:
            raise Unavailable("无法核实目标是否转人工")
        items.append(("handoff", rules["handoff"], observation["handoff"]))
    if "max_latency_ms" in rules:
        if "target_latency_ms" not in observation:
            raise Unavailable("未取得实际目标耗时")
        items.append(("latency_within_budget", True, observation["target_latency_ms"] <= rules["max_latency_ms"]))
    return items
