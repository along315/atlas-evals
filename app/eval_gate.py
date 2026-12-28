"""离线 CI 入口。完整扫描受审场景，按门禁结果退出，不读写评测业务库。"""

import argparse
import json
import math
import os
import re
import shlex
from uuid import uuid4

from .core import Actor
from .eval_cases import discover, verify_catalog
from .eval_engine import LOCAL_TARGETS, evaluate, summarize


def main() -> int:
    """读取命令行靶端及整数或小数阈值。无函数参数，返回 int 退出码，非法选项由 argparse 抛 SystemExit。"""
    parser = argparse.ArgumentParser(description="运行隔离评测，输出 JSON 证据和真实退出码")
    parser.add_argument("--target", choices=sorted(LOCAL_TARGETS), default="fixed")
    parser.add_argument("--threshold", type=float, default=os.getenv("ATLAS_EVAL_THRESHOLD", "0.95"))
    parser.add_argument("--case", help="仅诊断此场景代号，子集不能作为发布凭据")
    parser.add_argument("--full", action="store_true", help="包含每条脱敏执行证据")
    args = parser.parse_args()
    if not math.isfinite(args.threshold) or not 0 <= args.threshold <= 1:
        parser.error("阈值须为 0 到 1 的有限数")
    identity = Actor("ci-evaluator", "service", "synthetic-ci", "隔离评测")
    samples = discover(identity.shop_id)
    verify_catalog(samples)
    selected = [sample for sample in samples if args.case is None or sample["code"] == args.case]
    if not selected:
        parser.error("场景代号未命中")
    results = [evaluate(sample, args.target, "offline", identity, str(uuid4())) for sample in selected]
    for row in results:
        # 命令行使用独立合成店铺，其编号不能用于其他店铺的 HTTP 回放。
        row["rerun"] = shlex.join(["python", "-m", "app.eval_gate", "--target", args.target,
                                    "--case", row["scenario"], "--full"])
    summary = summarize(selected, results, {sample["id"] for sample in samples}, args.threshold, "completed")
    revision = os.getenv("GITHUB_SHA", "")
    summary.update(target=args.target, judge="offline", threshold=args.threshold,
                   revision=revision if re.fullmatch("[a-fA-F0-9]{40,64}", revision) else None,
                   results=[row for row in results if args.full or row["status"] != "pass"])
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["gate"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
