"""同样的题面、总量和升幅，只改变组的分布，检查模型是否会改变下一步。"""

import argparse
import asyncio
from contextlib import AsyncExitStack
from dataclasses import asdict
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from check_unseen_db import build

from app.models.client import ModelClient
from app.olist.adaptive import adaptive_prompt, adaptive_registry
from app.runtime.agent import Agent
from app.runtime.budget import Budget


QUESTION = ("调查 2025 年 2 月与 1 月相比，每次连接断开的比例是否上升。每个连接只计一次，dropped=1 算断开。"
            "先检验终端类型的样本构成改变这一假设。还可以查网络类型，请根据第一个结果决定是否继续。"
            "找到能解释主要升幅的构成因素就停止。")


def database(swap):
    records = []
    for month, sizes in (("2025-01", (40, 10)), ("2025-02", (10, 40))):
        for high, count in enumerate(sizes):
            for other in (0, 1):
                terminal, network = (other, high) if swap else (high, other)
                for i in range(count):
                    records.append((len(records)+1, month, ("台式", "移动")[terminal],
                                    ("有线", "无线")[network], int(i < count // (2 if high else 10))))
    return """CREATE TABLE connection(session_id INTEGER PRIMARY KEY, month TEXT,
                 terminal TEXT, network TEXT, dropped INTEGER);
              INSERT INTO connection VALUES """ + ",".join(map(str, records)) + ";"


def grade(result, swap):
    if result.status != "completed":
        return result.reason
    if [e["name"] for e in result.evidence] != ["compare_rate", "test_factor"] + ["test_factor"] * int(swap):
        return "没有按证据停止或追加分组"
    summary, *steps = result.evidence
    if [r[:3] for r in summary["data"]["rows"]] != [["2025-01", 100, 18], ["2025-02", 100, 42]]:
        return "总量或命中数错误"
    for pos, step in enumerate(steps):
        if step["arguments"]["hypothesis"] != "mix":
            return "没有检验指定的构成假设"
        actual = {label: rest for label, *rest in step["data"]["rows"]}
        if swap and pos == 0:
            expected = {"台式": [50, 9, 50, 21], "移动": [50, 9, 50, 21]}
        elif swap:
            expected = {"有线": [80, 8, 20, 2], "无线": [20, 10, 80, 40]}
        else:
            expected = {"台式": [80, 8, 20, 2], "移动": [20, 10, 80, 40]}
        if actual != expected or f"[{pos+2}]" not in result.answer:
            return "分组统计、路径或引用不符"
    if "样本构成贡献 +24.000 个百分点" not in result.answer:
        return "解释升幅不符"
    if swap and "样本构成贡献 +0.000 个百分点" not in result.answer:
        return "未披露首个假设失败"
    return ""


async def run(path):
    passed = 0
    budget = Budget()
    async with AsyncExitStack() as stack:
        model = await stack.enter_async_context(ModelClient())
        out = stack.enter_context(path.open("x", encoding="utf-8"))
        for trial in (1, 2):
            for swap in (False, True) if trial == 1 else (True, False):
                folder = Path(stack.enter_context(TemporaryDirectory()))
                # 两个快照使用相同结构和版本标签，不在问题或提示词中暴露实验分组。
                catalog = build(folder, "connections", database(swap))
                agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog), budget)
                events = []
                result = await agent.run(QUESTION, on_event=events.append)
                error = grade(result, swap)
                passed += not error
                record = dict(trial=trial, swap=swap, model=model.chat_model, budget=asdict(budget),
                              tools=[e.data["name"] for e in events if e.kind == "tool.started"],
                              failures=[e.data["code"] for e in events if e.kind == "tool.failed"],
                              plan_retries=[e.data["code"] for e in events if e.kind == "plan.retry"],
                              review_retries=[e.data["code"] for e in events if e.kind == "verification.retry"],
                              rejected=[e.data["code"] for e in events if e.kind == "verification.failed"],
                              diagnostics=[e.data["summary"] for e in events if e.kind == "tool.failed"],
                              extra_calls=result.calls - (3 if swap else 2) if not error else None,
                              status=result.status, answer=result.answer, error=error, calls=result.calls,
                              tokens=result.usage.total_tokens, elapsed_ms=events[-1].elapsed_ms,
                              steps=[{"name": e["name"], "arguments": e["arguments"],
                                      "rows": e["data"]["rows"]} for e in result.evidence])
                print(json.dumps(record, ensure_ascii=False), file=out, flush=True)
                print(trial, "网络变化" if swap else "终端变化", error or "通过", result.calls, flush=True)
    return int(passed != 4)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    sys.exit(asyncio.run(run(parser.parse_args().out)))
