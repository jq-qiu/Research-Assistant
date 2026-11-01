"""L1 第二探针：第二个业务用数据内 `populations` 声明自定义分母（「已关闭工单」）。

复用 support_probe 的库与流程，额外在库里放一张 populations 声明表，
验证 `monthly_population` 能读出它并跑通「已关闭工单」口径的调查。
不调用真实模型（AsyncMock 预设回复）。
"""

import asyncio
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "evals")]

from check_unseen_db import build  # noqa: E402
from app.olist.adaptive import adaptive_prompt, adaptive_registry  # noqa: E402
from app.runtime.agent import Agent  # noqa: E402
from app.runtime.budget import Budget  # noqa: E402


SUPPORT = """
CREATE TABLE tickets(
  ticket_id INTEGER PRIMARY KEY,
  month TEXT,
  team TEXT,
  state TEXT,
  reopened INTEGER
);
INSERT INTO tickets VALUES
(1,'2025-01','A','closed',0),(2,'2025-01','A','open',1),(3,'2025-01','B','closed',1),
(4,'2025-01','B','closed',0),(5,'2025-01','C','closed',0),(6,'2025-01','C','closed',1),
(7,'2025-02','A','closed',1),(8,'2025-02','A','closed',1),(9,'2025-02','B','open',0),
(10,'2025-02','B','closed',0),(11,'2025-02','C','closed',0),(12,'2025-02','C','closed',1);
CREATE TABLE populations(name TEXT, definition TEXT, condition TEXT);
INSERT INTO populations VALUES ('closed', '已关闭工单', 'state=' || char(39) || 'closed' || char(39));
"""

QUESTION = "2025年2月比1月，已关闭工单中复开工单占比上升了吗？复开工单算命中。按团队分组。"
TASK = dict(metric="复开工单占比", direction="up", periods=["2025-01", "2025-02"],
            population="closed", axes=["团队"], axis_columns=["team"],
            hit_definition="复开工单")
SQL = ("SELECT month AS period, ticket_id AS entity, reopened AS hit, team AS a "
       "FROM tickets WHERE state = 'closed'")


def request(name, **args):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"c_{name}", "type": "function",
         "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


async def run():
    with TemporaryDirectory() as directory:
        catalog = build(Path(directory), "support-declared", SUPPORT)
        # 声明表被 monthly_population 读成自定义分母，且不暴露给模型
        assert "closed" in catalog.populations, catalog.populations
        assert "populations" not in catalog.describe()
        model = AsyncMock()
        model.chat.side_effect = [
            {"content": json.dumps({"decision": "approve", "task": TASK})},
            request("compare_rate", sql=SQL),
            request("test_factor", sample_id=1, axis="a", hypothesis="mix"),
            {"content": "完成"},
            {"content": json.dumps({"decision": "approve"})},
        ]
        agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog), Budget(max_calls=8, max_turns=8))
        result = await agent.run(QUESTION)
        print("status:", result.status, result.reason, "calls:", result.calls)
        print(result.answer)
        if result.status != "completed":
            raise SystemExit(1)
        # 独立答案：已关闭工单。1 月 closed 共 5 单(A1,B2,C2)，reopened 2 单 -> 40%
        # 2 月 closed 共 5 单(A2,B3,C4? 见数据) 逐行手算：
        #   1月: A closed: #1 reopened0, #3 B closed reopened1, #4 B closed 0,
        #        #5 C closed 0, #6 C closed 1 -> 5 单, 2 复开 -> 40%
        #   2月: A closed: #7 1, #8 1; B closed: #10 0; C closed: #11 0, #12 1 -> 5 单, 3 复开 -> 60%
        # 变化 +20 个百分点
        assert "+20.000" in result.answer, result.answer


if __name__ == "__main__":
    asyncio.run(run())
