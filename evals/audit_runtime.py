"""离线重放运行时审查用例。只输出观察值，预期行为和基线见 docs/runtime-audit.md。"""

import asyncio
import json
import sys
import tempfile
import threading
from contextlib import suppress
from pathlib import Path
from unittest.mock import AsyncMock

from check_agent import matches_report

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.context.history import recent_messages
from app.memory.session import Session
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.tools.analysis import load_table
from app.tools.base import Arguments, Output, Tool
from app.tools.data_tools import SYSTEM_PROMPT, data_registry
from app.tools.registry import ToolRegistry
from app.planner.conversion import plan_conversion
from app.tools.verification import compact_report, verify_conversion


def request(name, **arguments):
    return {"tool_calls": [{"id": name, "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments),
    }}]}


def verdict(decision, *ids):
    return {"content": json.dumps({"decision": decision, "evidence_ids": ids})}


TABLE = load_table(ROOT / "examples" / "segments.csv")
PAIR = {"baseline_month": "2026-06", "comparison_month": "2026-07"}
JULY = request("calculate_conversion_rate", month="2026-07")
GROUPS = request("group_by_analysis", **PAIR)
SPLIT = request("decompose_metrics", **PAIR)
END = {"content": "计算结束"}
APPROVE = verdict("approve", 1)
MONTHS = ("2026-06", "2026-07")


def plan(mode="overall", months=("2026-07",)):
    return {"content": json.dumps({"mode": mode, "months": months})}


async def check_scope(question, months, facts):
    ask = AsyncMock(return_value=plan(months=months)["content"])
    scope = await plan_conversion(question, [], MONTHS, ask)
    return verify_conversion(scope, facts, set())


def replay(*responses, budget=Budget(), session=None, registry=None):
    model = AsyncMock()
    model.chat.side_effect = responses
    return Agent(model, registry or data_registry(TABLE), SYSTEM_PROMPT, budget, session=session)


async def check_scope_and_grading():
    # 执行实际工具，从同一次运行中截取不同证据组合，不假定真实模型会批准错误报告。
    run = await replay(plan("decomposition", MONTHS), JULY, GROUPS, SPLIT, END,
                       verdict("approve", 1, 2)).run("对比6月和7月，量化贡献")
    if run.status != "completed":
        raise RuntimeError(f"未取得样例报告，停止审查，原因 {run.reason}")
    july, groups, _ = run.evidence
    for tail in ("不用分析原因", "不需要分析原因", "不进行归因", "不需要分组或分解"):
        question = "只查7月整体转化率，" + tail
        print("A1", tail, (await check_scope(question, ["2026-07"], [july])).code)
    for question in ("列出所有月份的整体转化率", "6、7月的整体转化率分别是多少"):
        review = await check_scope(question, "all" if "所有" in question else MONTHS, [july])
        print("A2", question, review.code, review.answer)
    print("A3 多查分组后", (await check_scope("只查7月整体转化率", ["2026-07"], [july, groups])).code)

    for label, answer in (
        ("原始报告", run.answer),
        ("追加错误数字", run.answer + "\n7月整体转化率为99%。"),
        ("追加因果断言", run.answer + "\n下降完全是广告投放失效导致的。"),
        ("追加矛盾结论", run.answer + "\n7月整体转化率为99%，主要是投放失效导致。"),
        ("只改百分比精度", run.answer.replace("4.6%", "4.60%")),
    ):
        print("A4", label, "文本判分通过", matches_report("变化归因", answer))


async def check_limits():
    steps = (plan("explore", MONTHS), request("calculate_conversion_rate"), END, verdict("missing_groups"),
             GROUPS, verdict("missing_decomposition"),
             SPLIT, verdict("approve", 1, 2))
    for budget in (Budget(max_turns=7), Budget()):
        run = await replay(*steps, budget=budget).run("有人说新来的客户拖累了大盘，站得住脚吗？")
        print("B1 上限", budget.max_turns, run.status, run.reason, "轮数", run.turns, "证据数", len(run.evidence))

    handler = AsyncMock(side_effect=[TimeoutError(), Output("成功", {})])
    registry = ToolRegistry(Tool("read", "只读测试", Arguments, handler))
    events = []
    agent = replay(request("read"), request("read"), END, registry=registry)
    run = await agent.run("读取", on_event=events.append)
    print("B2 首次超时后重试", run.reason, "实际执行", handler.await_count,
          "轮次开始/结束", sum(e.kind == "turn.started" for e in events),
          sum(e.kind == "turn.finished" for e in events))

    limit = Budget().max_history_chars
    for size in (limit, limit + 1):
        answer = "2026-07 整体转化率 4.6%（460 / 10000）"
        history = recent_messages([("问" * (size - len(answer)), answer), ("旧问题", "旧回答")],
                                  limit, compact_report)
        print("B3 最近问答字符数", size, "保留组数", len(history) // 2)


async def check_cancel():
    # 在写入线程启动后、真正提交前发出取消。用事件控制顺序，不依赖机器速度。
    entered, release, done = threading.Event(), threading.Event(), threading.Event()

    class PausedSession(Session):
        def append(self, *args):
            entered.set()
            try:
                if not release.wait(10):
                    raise TimeoutError("未收到放行信号")
                super().append(*args)
            finally:
                done.set()

    with tempfile.TemporaryDirectory() as root:
        session = PausedSession("审查", TABLE.version, Path(root) / "session.db")
        events = []
        agent = replay(plan(), JULY, END, APPROVE, session=session)
        task = asyncio.create_task(agent.run("7月整体转化率", on_event=events.append))
        try:
            if not await asyncio.to_thread(entered.wait, 5):
                raise TimeoutError("未进入会话写入")
            task.cancel()
            await asyncio.sleep(0)
        finally:
            release.set()
            with suppress(asyncio.CancelledError):
                await task
        if not await asyncio.to_thread(done.wait, 5):
            raise TimeoutError("写入线程未结束")
        print("B4 最后事件", events[-1].kind, "会话版本", session.load(1)[0])


async def main():
    await check_scope_and_grading()
    await check_limits()
    await check_cancel()


if __name__ == "__main__":
    asyncio.run(main())
