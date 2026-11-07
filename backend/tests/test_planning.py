"""结构化规划必须服从本次数据范围，工具多查或少查都不能改变报告目标。"""

import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from app.runtime.agent import Agent
from app.tools.analysis import load_table
from app.tools.data_tools import SYSTEM_PROMPT, data_registry
from tests.goals import goal
from tests.test_semantic import DRAFT, GROUPS, RATE, SPLIT, decision, request


class PlanningTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.table = load_table(Path(__file__).resolve().parents[2] / "examples" / "segments.csv")
        self.model = AsyncMock()

    async def run_case(self, question, *messages, hybrid=True):
        self.model.chat.side_effect = messages
        agent = Agent(self.model, data_registry(self.table, semantic_review=hybrid), SYSTEM_PROMPT)
        return await agent.run(question)

    async def test_planner_is_isolated_and_cannot_call_tools(self):
        for invalid in (RATE, DRAFT, {"content": '{"mode":"overall","months":"all","sql":"私密文本"}'}):
            result = await self.run_case("七月", invalid)
            self.assertEqual((result.reason, result.calls), ("invalid_plan", 0))
            self.assertNotIn("私密文本", result.answer)
        call = self.model.chat.await_args
        self.assertEqual(call.kwargs["tools"], [])
        self.assertTrue(call.kwargs["json_output"])
        self.assertEqual(json.loads(call.args[0][1]["content"])["available_months"], ["2026-06", "2026-07"])

    async def test_ambiguous_or_inconsistent_periods_never_execute(self):
        for question, plan in (
            ("6、7月各是多少", goal()),
            ("2026年七月", goal(months=["2026-06"])),
            ("2026-07", goal(months=["2026-08"])),
            ("7月", goal(months="all")),
            ("分组对比", goal("groups", ["2026-07"])),
            ("证明投放失效", goal("unsupported", [])),
            ("那个月", goal("clarify", [])),
        ):
            with self.subTest(question=question):
                result = await self.run_case(question, plan)
                self.assertEqual((result.status, result.calls), ("needs_input", 0))

    async def test_extra_tools_never_expand_an_overall_report(self):
        for hybrid in (True, False):
            result = await self.run_case("只查7月整体转化率，不需要分析原因", goal(), RATE, GROUPS,
                                         SPLIT, DRAFT, decision("approve", 1), hybrid=hybrid)
            self.assertEqual(result.answer, "2026-07 整体转化率 4.6%（460 / 10000）")
            if hybrid:
                payload = json.loads(self.model.chat.await_args.args[0][-1]["content"])
                self.assertEqual(payload["scope"]["months"], ["2026-07"])
                self.assertEqual(payload["scope"]["mode"], "overall")
                self.assertEqual(len(payload["evidence"]), 1)

    async def test_all_months_require_full_coverage_before_review(self):
        for question, plan in (("所有月份的转化率", goal()), ("6、7月分别是多少", goal(months="all"))):
            self.model.reset_mock()
            result = await self.run_case(question, plan, RATE, DRAFT,
                                         request("calculate_conversion_rate", month="2026-06"),
                                         DRAFT, decision("approve", 1))
            self.assertEqual(result.status, "completed")
            self.assertIn("2026-06", self.model.chat.await_args_list[3].args[0][-1]["content"])
            self.assertEqual(result.answer.splitlines(), [
                "2026-06 整体转化率 8.4%（840 / 10000）", "2026-07 整体转化率 4.6%（460 / 10000）",
            ])
