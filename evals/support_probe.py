"""第二个真实业务探针：客服工单两期比率调查，复用 adaptive 机制，不调用真实模型。

用一个带 ticket_id 主键和 month 月份列的新库验证现有调查机制可以跑通，
并记录卡点（见 docs/limitations.md 的 L1）。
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
  priority TEXT,
  first_response_minutes INTEGER,
  reopened INTEGER
);
INSERT INTO tickets VALUES
(1,'2025-01','A','高',90,0),(2,'2025-01','A','高',130,1),(3,'2025-01','B','高',45,0),
(4,'2025-01','B','高',200,0),(5,'2025-01','C','高',80,0),(6,'2025-01','C','高',150,1),
(7,'2025-02','A','高',110,0),(8,'2025-02','A','高',160,0),(9,'2025-02','B','高',60,0),
(10,'2025-02','B','高',90,1),(11,'2025-02','C','高',70,0),(12,'2025-02','C','高',120,1);
"""

QUESTION = "2025年2月比1月，首次响应超过120分钟的工单占比下降了吗？按团队分组，剔除重点组复查。"
TASK = dict(metric="首次响应超过120分钟的工单占比", direction="down", periods=["2025-01", "2025-02"],
            population="all", axes=["团队"], axis_columns=["team"],
            hit_definition="首次响应超过120分钟", probe_request="剔除重点组复查")
SQL = "SELECT month AS period, ticket_id AS entity, (first_response_minutes>120) AS hit, team AS a FROM tickets"


def request(name, **args):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"c_{name}", "type": "function",
         "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


async def run():
    with TemporaryDirectory() as directory:
        catalog = build(Path(directory), "support", SUPPORT)
        model = AsyncMock()
        model.chat.side_effect = [
            {"content": json.dumps({"decision": "approve", "task": TASK})},
            request("compare_rate", sql=SQL),
            request("test_factor", sample_id=1, axis="a", hypothesis="mix"),
            request("probe_driver", test_id=2),
            {"content": json.dumps({"decision": "approve"})},
        ]
        agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog), Budget(max_calls=8, max_turns=8))
        result = await agent.run(QUESTION)
        print("status:", result.status, result.reason, "calls:", result.calls)
        print(result.answer)
        if result.status != "completed":
            raise SystemExit(1)
        # 独立答案：一月 3/6=50%，二月 1/6=16.667%，下降 33.333 个百分点；
        # 剔除 B 后 2/4=50% -> 1/4=25%，仍下降 25 个百分点。
        assert "-33.333" in result.answer and "剔除 B 后趋势仍成立" in result.answer


if __name__ == "__main__":
    asyncio.run(run())
