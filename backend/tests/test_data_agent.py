"""用模拟模型驱动真实 CSV、DuckDB、工具注册表和事件流。"""

import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from tests.goals import goal
from app.runtime.agent import Agent
from app.runtime.budget import Budget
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
        # 本组专测不依赖评审模型的数值规则，混合审查另做独立测试。
        return Agent(self.model, data_registry(table or self.table, semantic_review=False), SYSTEM_PROMPT)

    async def test_direct_query_touches_only_needed_tool(self):
        self.model.chat.side_effect = [
            goal(), request("calculate_conversion_rate", month="2026-07"), {"content": "4.6%"},
        ]
        run = await self.agent().run("只问七月")
        self.assertEqual((run.status, run.calls), ("completed", 1))
        self.assertEqual(run.evidence[0]["data"], {
            "2026-07": {"visits": 10000, "conversions": 460, "rate_pct": 4.6},
        })

    async def test_month_mismatch_requests_fresh_evidence(self):
        self.model.chat.side_effect = [
            goal(), request("calculate_conversion_rate", month="2026-06"), {"content": "8.4%"},
            request("calculate_conversion_rate", month="2026-07"), {"content": "仍然是8.4%"},
        ]
        run = await self.agent().run("2026 年 7 月转化率是多少")
        self.assertEqual((run.status, run.calls), ("completed", 2))
        self.assertEqual(run.answer, "2026-07 整体转化率 4.6%（460 / 10000）")

    async def test_single_month_ignores_other_months_and_negated_requests(self):
        self.model.chat.side_effect = [goal(), request("calculate_conversion_rate"), {"content": "已完成"}]
        run = await self.agent().run("只查七月整体转化率，不用分析原因")
        self.assertEqual(run.answer, "2026-07 整体转化率 4.6%（460 / 10000）")
        self.assertEqual(run.calls, 1)

    async def test_premature_answer_leads_to_targeted_checks_and_grounded_report(self):
        self.model.chat.side_effect = [
            goal("attribution"), request("calculate_conversion_rate", month="2026-07"), {"content": "新访客变差了"},
            request("group_by_analysis", **PERIODS), {"content": "投放出了问题"},
            request("decompose_metrics", **PERIODS), {"content": "组内贡献 -4.8，构成贡献 +1.0"},
        ]
        events = []
        run = await self.agent().run("为什么7月比6月下降了？", on_event=events.append)
        self.assertEqual((run.status, run.calls, run.turns), ("completed", 3, 7))
        self.assertEqual([e.data["code"] for e in events if e.kind == "verification.failed"],
                         ["missing_groups", "missing_decomposition"])
        self.assertIn("group_by_analysis", self.model.chat.await_args_list[3].args[0][-1]["content"])
        self.assertIn("decompose_metrics", self.model.chat.await_args_list[5].args[0][-1]["content"])
        self.assertIn("新访客转化率 2% → 3%", run.answer)
        self.assertIn("组内贡献 +1.00 个百分点，构成贡献 -4.80 个百分点，合计变化 -3.80 个百分点", run.answer)
        self.assertNotIn("投放出了问题", run.answer)
        self.assertNotIn("新访客变差", str(events))

    async def test_decomposition_must_match_group_periods(self):
        table = Dataset("扩展样本", self.table.rows + (("2026-08", "老访客", 100, 10),
                                                         ("2026-08", "新访客", 100, 3)), ())
        self.model.chat.side_effect = [
            goal("attribution"), request("group_by_analysis", **PERIODS),
            request("decompose_metrics", baseline_month="2026-06", comparison_month="2026-08"),
            {"content": "已完成"}, {"content": "直接结束"},
        ]
        run = await self.agent(table).run("2026-06 至 2026-07 的下降原因")
        self.assertEqual((run.status, run.reason), ("failed", "insufficient_evidence"))
        self.assertIn("2026-06 至 2026-07", run.answer)

    async def test_verification_cannot_exceed_budget(self):
        for budget in (Budget(max_turns=3), Budget(max_calls=1)):
            self.model.chat.side_effect = [
                goal("attribution"), request("calculate_conversion_rate", month="2026-07"), {"content": "推测下降原因"},
            ]
            run = await Agent(self.model, data_registry(self.table), SYSTEM_PROMPT, budget).run("下降原因")
            self.assertEqual((run.status, run.reason, run.turns), ("failed", "insufficient_evidence", 3))

    async def test_direction_and_contributions_are_computed_from_input(self):
        table = Dataset("反向样例", tuple(
            ("2026-07" if m == "2026-06" else "2026-06", g, v, c) for m, g, v, c in self.table.rows
        ), ())
        self.model.chat.side_effect = [
            goal("attribution"), request("group_by_analysis", **PERIODS), request("decompose_metrics", **PERIODS),
            {"content": "整体下降了"},
        ]
        result = await self.agent(table).run("为什么整体转化率提高了")
        self.assertIn("组内贡献 -1.00 个百分点，构成贡献 +4.80 个百分点，合计变化 +3.80 个百分点", result.answer)
        self.assertIn("整体转化率反而提高", result.answer)

    async def test_new_decision_is_based_on_the_last_observation(self):
        async def decide(messages, **options):
            if options["json_output"]:
                return goal("attribution")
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
        self.model.chat.assert_not_awaited()

    async def test_new_group_needs_clarification(self):
        table = Dataset("新增分组", self.table.rows + (("2026-07", "新增访客", 100, 1),), ())
        self.model.chat.side_effect = [goal("attribution"), request("decompose_metrics", **PERIODS)]
        run = await self.agent(table).run("分析原因")
        self.assertEqual(run.status, "needs_input")
        self.assertIn("分组不一致", run.answer)
        self.assertFalse(run.evidence)

    async def test_missing_period_and_forbidden_path_cannot_be_used(self):
        self.model.chat.side_effect = [
            goal(), request("profile_dataset", path="不允许读取的文件"),
            request("calculate_conversion_rate", month="2026-03"),
            request("profile_dataset"), {"content": "随便给出一个结果"},
        ]
        events = []
        run = await self.agent().run("查转化率", on_event=events.append)
        self.assertEqual(run.reason, "no_evidence")
        self.assertEqual([e.data["code"] for e in events if e.kind == "tool.failed"],
                         ["invalid_arguments", "bad_request"])
        self.assertNotIn("不允许读取的文件", str(events))
