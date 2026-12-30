"""同题同模型的独立迁移评测。参考计数和分组只供评分使用。

三批题共用同一套结构与评分器：batch1（影院/速递）、batch2（挂号/维修）、batch3（餐厅/包裹/借阅）。
"""

import argparse
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from holdout_cases import BATCH2, COUNTS, GROUPS, SCHEMAS, TRIALS
from holdout_cases_batch3 import BATCH3


ROOT = Path(__file__).resolve().parents[1]


def batch(name):
    """按名称返回一批题目（默认首批，batch2/batch3 为后续新增批次）。"""
    if name == "batch2":
        return BATCH2["trials"], BATCH2["counts"], BATCH2["groups"], BATCH2["schemas"]
    if name == "batch3":
        return BATCH3["trials"], BATCH3["counts"], BATCH3["groups"], BATCH3["schemas"]
    return TRIALS, COUNTS, GROUPS, SCHEMAS


def score(case, result, *, counts=COUNTS, groups=GROUPS):
    if result.status == "needs_input":
        return "通过" if case.missing and case.missing in result.answer and not result.evidence else "澄清错误"
    if result.status != "completed":
        return "执行失败"
    if case.missing:
        return "澄清错误"
    cases = result.evidence
    start = max((i for i, e in enumerate(cases) if e["name"] == "compare_rate"), default=-1)
    if start < 0:
        return "执行失败"
    sample = cases[start]
    args = sample["arguments"]
    months = list(case.periods)
    if args["direction"] != case.direction or args["periods"] != months:
        return "理解错误"
    old, new = [counts[case.db][m] for m in months]
    raw = [[month, 4, sum(hits)] for month, hits in zip(months, (old, new), strict=True)]
    if [r[:3] for r in sample["data"]["rows"]] != raw:
        return "计算错误"
    delta = 25 * (sum(new) - sum(old))
    if f"变化 {delta:+.3f} 个百分点。[{start+1}]" not in result.answer:
        return "计算错误"
    for month, n, hits in raw:
        if f"期次 {month} · 样本数 {n} · 命中数 {hits} " not in result.answer:
            return "计算错误"
    confirmed = (delta > 0) if case.direction == "up" else (delta < 0)
    # Level 3 追加维度（test_dimension）是额外分析，不算路径偏离；其余结果照原规则核对。
    tail = [e for e in cases[start+1:] if e.get("name") != "test_dimension"]
    if not confirmed:
        return "通过" if not tail and "未出现预期的" in result.answer else "理解错误"
    if len(tail) != 1 or tail[0]["name"] != "test_factor" or tail[0]["arguments"]["sample_id"] != start+1:
        return "理解错误"
    expected = sorted([label, 2, old[i], 2, new[i]] for i, label in enumerate(groups[case.db]))
    if sorted(tail[0]["data"]["rows"]) != expected or f"[{start+2}]" not in result.answer:
        return "计算错误"
    return "通过"


async def run(args):
    # 旧版从 git archive 导出的独立代码目录加载，共用当前环境的依赖和本机客户端配置。
    sys.path.insert(0, str(args.backend.resolve()))
    from app.memory.session import Session
    from app.models.client import ModelClient
    from app.olist.adaptive import adaptive_prompt, adaptive_registry
    from app.runtime.agent import Agent
    from check_unseen_db import build

    trials, counts, groups, schemas = batch(args.batch)
    sources = [Path(__file__).with_name("holdout_cases.py")]
    if args.batch == "batch3":
        sources.append(Path(__file__).with_name("holdout_cases_batch3.py"))
    digest = hashlib.sha256(b"".join(path.read_bytes() for path in sources)).hexdigest()
    scores = Counter()
    with TemporaryDirectory() as temp, args.out.open("x", encoding="utf-8") as out:
        folder = Path(temp)
        catalogs = {key: build(folder, key, ddl) for key, ddl in schemas.items()}
        async with ModelClient(ROOT / "backend" / ".env") as model:
            for case in trials:
                cat = catalogs[case.db]
                session = Session(case.session, cat.version, folder / "history.db") if case.session else None
                agent = Agent(model, adaptive_registry(cat), adaptive_prompt(cat), session=session)
                events = []
                result = await agent.run(case.question, on_event=events.append)
                from four_axis import classify
                from trajectory import Expectation
                verdict = score(case, result, counts=counts, groups=groups)
                # 四列归因：理解 / 计算 / 路径 / 报告，互不替代。
                if case.missing:
                    required = ()
                elif result.status == "completed":
                    required = ("compare_rate", "test_factor")
                else:
                    required = ()
                def execution_check(r, case=case, counts=counts, groups=groups):
                    # B4：execution 列不再恒为 not_available。这里只用「理解/执行」类判据
                    # （方向、期间、两期计数、分组计数），报告文本是否逐行匹配留给 report 列。
                    verdict = score(case, r, counts=counts, groups=groups)
                    if verdict == "通过":
                        return True, "两期与分组计数与独立期望一致"
                    if verdict in {"理解错误", "计算错误", "执行失败"}:
                        return False, f"独立评分：{verdict}"
                    if verdict == "澄清错误":
                        return False, "缺字段题未在取证前澄清"
                    return True, "证据计数与独立期望一致（报告问题另记 report 列）"

                columns = classify(result, Expectation(required, "subset") if required else None,
                                   execution_check=execution_check,
                                   report_check=lambda r: "" if score(case, r, counts=counts, groups=groups) == "通过"
                                   else score(case, r, counts=counts, groups=groups))
                scores[verdict] += 1
                record = dict(key=case.key, batch=digest, model=model.chat_model, verdict=verdict,
                              columns=columns,
                              status=result.status, reason=result.reason, tokens=result.usage.total_tokens,
                              turns=result.turns, calls=result.calls, answer=result.answer,
                              plan_retries=[e.data["code"] for e in events if e.kind == "plan.retry"],
                              tool_errors=[{"code": e.data["code"], "summary": e.data["summary"]}
                                           for e in events if e.kind == "tool.failed"],
                              rejected=[e.data["code"] for e in events if e.kind == "verification.failed"],
                              evidence=[{"name": e["name"], "arguments": e["arguments"], "rows": e["data"]["rows"]}
                                        for e in result.evidence])
                print(json.dumps(record, ensure_ascii=False), file=out, flush=True)
                print(case.key, verdict, result.reason, result.usage.total_tokens, flush=True)
    print(dict(scores))
    return int(scores["通过"] != len(trials))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", type=Path, default=ROOT / "backend")
    parser.add_argument("--batch", choices=("batch1", "batch2", "batch3"), default="batch1")
    parser.add_argument("--out", required=True, type=Path)
    sys.exit(asyncio.run(run(parser.parse_args())))
