"""Level 3 真题：两个声明维度都不足以解释变化时，模型应追加第三个候选维度。

题面只让模型按 region 调查（一个声明维度），而 region/channel 都不含变化差异，
只有 tier 解释得了 16/40 → 28/40 的上升。模型应先 test_factor(region)，
发现不达标后调用 test_dimension(column=tier)。
"""

import argparse
import asyncio
from dataclasses import asdict
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from adaptive_cases import ddl_level3
from adaptive_grading import level3_grade
from check_unseen_db import build

from app.models.client import ModelClient
from app.olist.adaptive import adaptive_prompt, adaptive_registry
from app.runtime.agent import Agent
from app.runtime.budget import Budget


QUESTION = ("比较 2025 年 6 月和 5 月按月份统计的按时交付订单占比，on_time=1 算按时。"
            "占比上升了吗？按区域和渠道调查，没有先后顺序要求，可以自行选择检验哪些可分组维度，"
            "直到找到各组涨幅不同的维度为止。"
            "列出两期统计与所检验维度的构成贡献和组内变化贡献。")


async def run(args):
    budget = Budget()
    passed = 0
    with TemporaryDirectory() as folder, args.out.open("x", encoding="utf-8") as out:
        catalog = build(Path(folder), "store", ddl_level3())
        async with ModelClient() as model:
            for trial in range(1, args.trials + 1):
                agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog), budget)
                events = []
                started = monotonic()
                result = await agent.run(QUESTION, on_event=events.append)
                elapsed = round(monotonic() - started, 2)
                error = level3_grade(result)
                passed += not error
                record = dict(trial=trial, model=model.chat_model, budget=asdict(budget),
                              status=result.status, reason=result.reason, error=error, passed=not error,
                              calls=result.calls, turns=result.turns, seconds=elapsed,
                              tokens=result.usage.total_tokens, answer=result.answer,
                              tools=[e.data["name"] for e in events if e.kind == "tool.started"],
                              diagnostics=[e.data["summary"] for e in events if e.kind == "tool.failed"],
                              rejected=[e.data["code"] for e in events if e.kind == "verification.failed"],
                              evidence=[{"name": e["name"], "arguments": e["arguments"],
                                         "rows": e["data"].get("rows")} for e in result.evidence])
                print(json.dumps(record, ensure_ascii=False), file=out, flush=True)
                print(trial, error or "通过", result.calls, flush=True)
    print(passed, "/", args.trials)
    return int(passed != args.trials)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--out", type=Path, required=True)
    sys.exit(asyncio.run(run(parser.parse_args())))
