"""在同一批只读快照上重复评测，分别保存每次运行的结果、开销和失败信息。"""

import argparse
import asyncio
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from adaptive_cases import CASES, CELLS, ddl, expected
from check_unseen_db import build

from app.models.client import ModelClient
from app.olist.snapshot import snapshot_prompt, snapshot_registry
from app.runtime.agent import Agent
from app.runtime.budget import Budget


FIELDS = ("期次", "样本数", "命中数", "剔除组")


def grade(case, result):
    if case.missing:
        return "" if (result.status == "needs_input" and case.missing in result.answer
                      and not result.evidence) else "未在查询前澄清缺失字段"
    if result.status != "completed":
        return f"{result.status}/{result.reason}"
    # 不限制查询次数和中间路线，只比较交付的行与其实际引用的原始结果。
    actual = []
    cited = {int(i) for i in re.findall(r"\[(\d+)\]", result.answer)}
    if not cited or min(cited) < 1 or max(cited) > len(result.evidence):
        return "缺失或越界引用"
    for i in cited:
        fact = result.evidence[i-1]["data"]
        columns = fact.get("columns", [])
        if not set(FIELDS).issubset(columns):
            continue
        for row in fact["rows"]:
            actual.append(tuple(row[columns.index(k)] for k in FIELDS))
    if not any(sorted(actual, key=str) == sorted(ref, key=str) for ref in expected(case)):
        return "交付证据的期次、样本数、命中数或剔除组不符"
    lines = [line for line in result.answer.splitlines() if "期次" in line and "样本数" in line]
    if len(lines) != len(actual):
        return "交付统计行数不符"
    for row in actual:
        if not any(all(re.search(re.escape(k) + r"\s*[：:]?\s*" + re.escape(str(v)) + r"(?=\s|[，。·,]|$)", line)
                       for k, v in zip(FIELDS, row, strict=True)) for line in lines):
            return "交付数字无法在报告中逐行核对"
    return ""


async def run(args):
    budget = Budget()
    attempts = []
    with TemporaryDirectory() as folder, args.out.open("x", encoding="utf-8") as out:
        catalogs = {name: build(Path(folder), name, ddl(name)) for name in CELLS}
        async with ModelClient() as model:
            for trial in range(1, args.trials+1):
                for case in CASES:
                    catalog = catalogs[case.db]
                    if args.arm == "baseline":
                        prompt, registry = snapshot_prompt(catalog), snapshot_registry(catalog)
                    else:
                        from app.olist.adaptive import adaptive_prompt, adaptive_registry
                        prompt, registry = adaptive_prompt(catalog), adaptive_registry(catalog)
                    agent = Agent(model, registry, prompt, budget)
                    events = []
                    started = monotonic()
                    result = await agent.run(case.question, on_event=events.append)
                    elapsed = round(monotonic() - started, 2)
                    error = grade(case, result)
                    attempts.append(not error)
                    record = dict(arm=args.arm, trial=trial, case=case.key, model=model.chat_model,
                                  budget=asdict(budget), dataset=hashlib.sha256(ddl(case.db).encode()).hexdigest(),
                                  question=case.question, status=result.status, reason=result.reason, error=error,
                                  passed=not error, wrong_release=bool(error and result.status == "completed"),
                                  clarification=bool(case.missing), calls=result.calls, turns=result.turns,
                                  seconds=elapsed, tokens=result.usage.total_tokens, answer=result.answer,
                                  tools=[e.data["name"] for e in events if e.kind == "tool.started"],
                                  rejected=[e.data["code"] for e in events if e.kind == "verification.failed"],
                                  evidence=[{"name": e["name"], "arguments": e["arguments"], "data": e["data"]}
                                            for e in result.evidence])
                    print(json.dumps(record, ensure_ascii=False), file=out, flush=True)
                    print(args.arm, trial, case.key, error or "通过", elapsed, flush=True)
    print(sum(attempts), "/", len(attempts))
    return int(not all(attempts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", required=True, choices=("baseline", "adaptive"))
    parser.add_argument("--trials", type=int, default=2)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("重复次数必须为正数")
    sys.exit(asyncio.run(run(args)))
