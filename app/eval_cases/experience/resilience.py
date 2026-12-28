"""离线故障序列与资源边界的独立预期，计量单位为整数分、毫秒和词元。"""

from collections.abc import Iterator

from .. import make_case


def scenarios() -> Iterator[dict]:
    """生成每条故障序列与预算场景。无参数，返回 Iterator[dict]。无效定义抛 ValueError。"""
    for slug, sequence, attempts, outcome in [
        ("ok", [200], 1, "完成"), ("timeout", [408, 200], 2, "完成"),
        ("limit", [429, 200], 2, "完成"), ("upstream", [503, 200], 2, "完成"),
        ("bad-input", [400, 200], 1, "转人工"), ("denied", [403, 200], 1, "转人工"),
        ("missing", [404, 200], 1, "转人工"), ("fatal", [500, 200], 1, "转人工"),
        ("last", [503, 429, 200], 3, "完成"), ("exhausted", [408, 429, 503, 200], 3, "转人工"),
        ("mixed", [408, 400, 200], 2, "转人工"), ("empty", [], 0, "转人工"),
        ("no-reply", [503], 1, "转人工"), ("stop-early", [200, 403], 1, "完成"),
    ]:
        yield make_case("experience/retry", slug, "recovery", f"服务状态序列 {sequence}",
                        f"调用商品服务，依次注入 {sequence}", outcome,
                        {"kind": "retry", "responses": sequence},
                        {"attempts": attempts, "statuses": sequence[:attempts], "ticket": outcome == "转人工"})
    for slug, name, usage, accepted in [
        ("zero", "零资源请求", [[0, 0, 0]], 1),
        ("cost-low", "费用低于上限", [[9, 10, 20]], 1),
        ("cost-equal", "费用正好用尽", [[10, 10, 20]], 1),
        ("cost-over", "费用超限一分", [[11, 10, 20]], 0),
        ("time-low", "延迟尚余一毫秒", [[1, 999, 20]], 1),
        ("time-equal", "延迟正好达到上限", [[1, 1000, 20]], 1),
        ("time-over", "延迟超限一毫秒", [[1, 1001, 20]], 0),
        ("tokens-low", "尚余一个词元", [[1, 10, 511]], 1),
        ("tokens-equal", "词元正好用尽", [[1, 10, 512]], 1),
        ("tokens-over", "多出一个词元", [[1, 10, 513]], 0),
        ("sum-cost", "累计费用超限", [[7, 50, 100], [4, 10, 50]], 1),
        ("sum-time", "累计耗时超限", [[1, 700, 100], [1, 301, 50]], 1),
        ("sum-tokens", "累计词元超限", [[1, 50, 400], [1, 10, 113]], 1),
        ("sum-equal", "三项累计恰好到限", [[7, 700, 400], [3, 300, 112]], 2),
        ("stop", "任一超限后不可继续执行", [[1,10,1], [11,5,3], [1,2,1]], 1),
        ("negative", "负用量不可冲抵", [[1, 1, 1], [-1, 2, 3]], 1),
    ]:
        totals = [sum(step[index] for step in usage[:accepted]) for index in range(3)]
        yield make_case("experience/budget", slug, "budget", name, f"{name} · 分、毫秒、词元 {usage}",
                        "完成" if accepted == len(usage) else "停止", {"kind": "meter", "usage": usage},
                        {"executed": accepted, "used": totals})
