"""比较角色由语序决定，目标月份可以早于基准月份。"""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.olist.periods import rate_comparison, specified_periods
from app.tools.base import ToolError
from app.tools.registry import RepairablePlan
from app.olist.adaptive import adaptive_registry
from tests.test_population import PLAN
from check_unseen_db import build
from adaptive_cases import ddl


class RatePeriodTests(unittest.IsolatedAsyncioTestCase):
    def test_comparison_wording_preserves_roles_in_both_date_orders(self):
        for target, baseline in (("2018-06", "2018-07"), ("2018-07", "2018-06")):
            a, b = [m.replace("-", "年") + "月" for m in (target, baseline)]
            questions = [f"{a}{word}{b}下降了吗？" for word in ("比", "相比", "相比于", "相较", "相较于", "相对于", "对比")]
            questions += [f"与{b}相比，{a}下降了吗？", f"相较于{b}，{a}下降了吗？",
                          f"相对于{b}，{a}下降了吗？", f"从{b}到{a}，下降了吗？", f"{a}与{b}相比下降了吗？"]
            for question in questions:
                with self.subTest(question=question):
                    self.assertEqual(specified_periods(question), [baseline, target])
                    with self.assertRaises(ToolError):
                        rate_comparison([target, baseline], question)

    def test_relative_intervals_conflicts_and_enumeration(self):
        self.assertEqual(specified_periods("2018年1月环比下降了吗"), ["2017-12", "2018-01"])
        self.assertEqual(specified_periods("2018年7月同比下降了吗"), ["2017-07", "2018-07"])
        self.assertEqual(specified_periods("比较2018年7月和2018年6月"), ["2018-06", "2018-07"])
        with self.assertRaises(ToolError):
            rate_comparison(["2018-06", "2018-07"], "2018年7月同比下降了吗")

    async def test_planner_receives_roles_and_rejects_a_reversed_model_plan(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        catalog = build(folder, "printing", ddl("printing"))
        planner = adaptive_registry(catalog).planner
        question = "2024年11月相较于2024年12月，返工工单占比下降了吗？有任意一次返工就算命中，按印刷类型调查。"
        decision = json.loads(PLAN["content"])
        decision["task"]["periods"] = ["2024-12", "2024-11"]
        ask = AsyncMock(return_value=json.dumps(decision, ensure_ascii=False))
        scope = await planner(question, [], {}, ask)
        self.assertEqual(scope["comparison"]["target"], "2024-11")
        payload = json.loads(ask.await_args.args[0][-1]["content"])
        self.assertEqual(payload["required_periods"], ["2024-12", "2024-11"])
        wrong = deepcopy(decision)
        wrong["task"]["periods"].reverse()
        with self.assertRaises(RepairablePlan) as rejected:
            await planner(question, [], {}, AsyncMock(return_value=json.dumps(wrong, ensure_ascii=False)))
        self.assertEqual(rejected.exception.code, "request_mismatch")
