"""换问法、跨轮和不完整观察期的公开 Olist 数据回归，预期值取自独立原始表统计。"""

import argparse
import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.memory.session import Session
from app.models.client import ModelClient
from app.olist.agent import PROMPT, olist_registry
from app.olist.catalog import load_catalog
from app.runtime.agent import Agent
from app.runtime.budget import Budget


@dataclass(frozen=True)
class Case:
    session: str
    question: str
    mode: str
    target: str
    baseline: str
    expected: tuple
    drill: bool
    direction: str | None = None
    follow: bool = False


# 销售按原始明细加总到分。比率依次核对两期的样本数和命中数。
CASES = (
    Case("间隔", "调查 2018 年七月的商品额比两个月前下滑的原因。", "decline", "07", "05",
         (97754469, 86795346), True),
    Case("间隔", "那六月呢？", "decline", "06", "04", (97353409, 85607786), True, follow=True),
    Case("间隔", "再看 5 月", "decline", "05", "03", (95335625, 97754469), False, follow=True),
    Case("物流", "2018-08 订单晚到率为何走高？", "late", "08", "07", (6156, 208, 6351, 393), True, "up"),
    Case("物流", "换成六月吧", "late", "06", "05", (6749, 443, 6096, 71), False, "up", True),
    Case("复购", "2018 年三月首购的买家，九十天复购率为何变低？", "repurchase", "03", "02",
         (6288, 163, 6774, 115), True, "down"),
    Case("留存", "调查 5 月新客次月留存下降原因。", "retention", "05", "04",
         (6582, 39, 6506, 34), True, "down"),
    Case("观察期", "调查 2018 年 7 月首购买家次月留存率下降的原因", "retention", "07", "06", (), False, "down"),
)


def check(case, result, session, events):
    if not case.expected:
        if (result.status != "needs_input" or result.calls != 1 or "完整观察期" not in result.answer
                or session.read(1)[0] != 0):
            return "未拦截不完整的观察期"
        return ""
    if result.status != "completed":
        return result.reason
    scope = session.read(1)[2].get("goal", {})
    if scope.get("mode") != case.mode or (case.direction and scope.get("direction") != case.direction):
        return "指标或变化方向不符"
    rows = result.evidence[0]["data"]["rows"]
    if [r[0] for r in rows] != [f"2018-{case.baseline}", f"2018-{case.target}"]:
        return "比较月份不符"
    actual = tuple(r[3] for r in rows) if case.mode == "decline" else tuple(x for r in rows for x in r[1:3])
    if actual != case.expected:
        return f"原始统计量不符 {actual}"
    if (len(result.evidence) > 1) != case.drill or any(
        f"[{i}]" not in result.answer for i in range(1, len(result.evidence)+1)
    ):
        return "下钻或引用不符"
    if case.follow and any(e.kind == "turn.started" and e.data["stage"] == "planner" for e in events):
        return "时间追问重复规划"
    return ""


async def run(live: bool):
    catalog = load_catalog()
    failures = 0
    async with AsyncExitStack() as stack:
        directory = Path(stack.enter_context(TemporaryDirectory()))
        if live:
            model = await stack.enter_async_context(ModelClient())
        for case in CASES:
            if not live:
                model = AsyncMock()
                replies = []
                if not case.follow:
                    replies.append({"content": json.dumps({"mode": case.mode, "direction": case.direction,
                                                           "target": case.target})})
                replies.append({"content": '{"decision":"approve","feedback":""}'})
                model.chat.side_effect = replies
            session = Session(case.session, catalog.version, directory / "sessions.db")
            agent = Agent(model, olist_registry(catalog), PROMPT, session=session, budget=Budget(max_history_pairs=1))
            events = []
            result = await agent.run(case.question, on_event=events.append)
            error = check(case, result, session, events)
            failures += bool(error)
            if error and result.status == "needs_input":
                print("澄清内容", result.answer[:180], flush=True)
            print(case.session, case.target, error or "通过", result.status, result.calls, "次查询", flush=True)
    print(f"{len(CASES)-failures}/{len(CASES)} 通过")
    return int(bool(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="使用已配置的模型，会消耗额度")
    sys.exit(asyncio.run(run(parser.parse_args().live)))
