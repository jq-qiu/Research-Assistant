"""用模拟模型驱动真实 CSV、DuckDB、工具注册表和事件流。"""

import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from app.runtime.agent import Agent
from app.tools.analysis import Dataset, load_table
from app.tools.data_tools import SYSTEM_PROMPT, data_registry


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
PERIODS = {"baseline_month": "2026-06", "comparison_month": "2026-07"}


def request(name: str, **kwargs) -> dict:
    return {"tool_calls": [{
        "type": "function", "id": f"call_{name}",
        "function": {"name": name, "arguments": json.dumps(kwargs)},
    }]}


class DataAgentTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.table = load_table(EXAMPLES / "segments.csv")
        self.model = AsyncMock()

    def agent(self, table=None):
        return Agent(self.model, data_registry(table or self.table), SYSTEM_PROMPT)

    async def test_direct_query_touches_only_needed_tool(self):
        self.model.chat.side_effect = [
            request("calculate_conversion_rate", month="2026-07"), {"content": "4.6%"},
        ]
        run = await self.agent().run("只问七月")
        self.assertEqual((run.status, run.calls), ("completed", 1))
        self.assertEqual(run.evidence[0]["data"], {
            "2026-07": {"visits": 10000, "conversions": 460, "rate_pct": 4.6},
        })

    async def test_new_decision_is_based_on_the_last_observation(self):
        async def decide(messages, **options):
            if messages[-1]["role"] == "user":
                return request("group_by_analysis", **PERIODS)
            result = json.loads(messages[-1]["content"])["data"]
            if result.get("reversal") and "periods" in result:
                return request("decompose_metrics", **PERIODS)
            return {"content": "已分析"}

        self.model.chat.side_effect = decide
        run = await self.agent().run("分析下降原因")
        self.assertEqual([e["name"] for e in run.evidence], ["group_by_analysis", "decompose_metrics"])
        data = run.evidence[1]["data"]
        self.assertEqual((data["fixed_pct"], data["within_pp"], data["mix_pp"], data["total_pp"]),
                         (9.4, 1.0, -4.8, -3.8))

        # 同一策略遇到同方向的样本时不应触发分解。
        aligned = Dataset("同向样例", (("2026-06", "A", 100, 8), ("2026-07", "A", 100, 9)), ())
        second = await self.agent(aligned).run("分析变化原因")
        self.assertEqual(second.calls, 1)
        self.assertFalse(second.evidence[0]["data"]["reversal"])
        self.assertNotEqual(run.run_id, second.run_id)

    async def test_missing_visits_stops_even_if_model_skips_profile(self):
        table = load_table(EXAMPLES / "missing_visits.csv")
        self.model.chat.return_value = request("calculate_conversion_rate", month="2026-07")
        events = [e async for e in self.agent(table).stream("七月转化率是多少")]
        self.assertEqual(events[-1].kind, "run.needs_input")
        self.assertIn("visits", events[-1].data["answer"])
        self.assertFalse(any(e.kind == "tool.succeeded" for e in events))
        self.model.chat.assert_awaited_once()

    async def test_new_group_needs_clarification(self):
        table = Dataset("新增分组", self.table.rows + (("2026-07", "新增访客", 100, 1),), ())
        self.model.chat.return_value = request("decompose_metrics", **PERIODS)
        run = await self.agent(table).run("分析原因")
        self.assertEqual(run.status, "needs_input")
        self.assertIn("分组不一致", run.answer)
        self.assertFalse(run.evidence)

    async def test_missing_period_and_forbidden_path_cannot_be_used(self):
        self.model.chat.side_effect = [
            request("profile_dataset", path="不允许读取的文件"),
            request("calculate_conversion_rate", month="2026-03"),
            request("profile_dataset"), {"content": "随便给出一个结果"},
        ]
        events = []
        run = await self.agent().run("查转化率", on_event=events.append)
        self.assertEqual(run.reason, "no_evidence")
        self.assertEqual([e.data["code"] for e in events if e.kind == "tool.failed"],
                         ["invalid_arguments", "bad_request"])
        self.assertNotIn("不允许读取的文件", str(events))
