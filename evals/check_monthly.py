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

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

from app.memory.session import Session
from app.models.client import ModelClient
from app.olist.agent import PROMPT, olist_registry
from app.olist.catalog import load_catalog
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from evals.monthly_grading import report_error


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
    days: int | None = None

    def reference(self) -> list[list]:
        months = [f"2018-{m}" for m in (self.baseline, self.target)]
        if self.mode == "decline":
            return [[m, n, n, cents, units] for m, (n, cents, units) in zip(months, self.expected, strict=True)]
        n, a, k, b = self.expected
        return [[months[0], n, a, 1], [months[1], k, b, 1]]


# 销售按原始商品行独立统计去重订单、总金额（分）、总件数。比率核对两期样本数和命中数。
CASES = (
    Case("间隔", "调查 2018 年七月的商品额比两个月前下滑的原因。", "decline", "07", "05",
         ((6749, 97754469, 7810), (6159, 86795346, 6963)), True),
    Case("间隔", "那六月呢？", "decline", "06", "04",
         ((6798, 97353409, 7827), (6099, 85607786, 7010)), True, follow=True),
    Case("间隔", "再看 5 月", "decline", "05", "03",
         ((7003, 95335625, 8017), (6749, 97754469, 7810)), False, follow=True),
    Case("物流", "2018-08 订单晚到率为何走高？", "late", "08", "07", (6156, 208, 6351, 393), True, "up"),
    Case("物流", "换成六月吧", "late", "06", "05", (6749, 443, 6096, 71), False, "up", True),
    Case("复购", "2018 年三月首购的买家，九十天复购率为何变低？", "repurchase", "03", "02",
         (6288, 163, 6774, 115), True, "down", days=90),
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
    if case.days and scope.get("days") != case.days:
        return "复购观察天数不符"
    if (len(result.evidence) > 1) != case.drill:
        return "下钻与实际涨跌方向不符"
    if case.follow and any(e.kind == "turn.started" and e.data["stage"] == "planner" for e in events):
        return "时间追问重复规划"
    return report_error(result, case.mode, case.reference(), direction=case.direction, days=case.days)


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
            if error:
                print("失败详情", result.reason, result.answer[:180], flush=True)
            print(case.session, case.target, error or "通过", result.status, result.calls, "次查询", flush=True)
    print(f"{len(CASES)-failures}/{len(CASES)} 通过")
    return int(bool(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="使用已配置的模型，会消耗额度")
    sys.exit(asyncio.run(run(parser.parse_args().live)))
