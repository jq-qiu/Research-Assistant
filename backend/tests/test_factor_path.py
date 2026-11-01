"""用同一份题面和两种真实分布检查分支，主动模拟跳步、早停和多查。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.olist.adaptive import adaptive_prompt, adaptive_registry, verify
from app.runtime.agent import Agent
from app.tools.registry import RepairablePlan
from tests.test_adaptive_eval import QUESTION, build, database
from tests.test_olist import APPROVED
from tests.test_semantic import request


TASK = dict(metric="每次连接断开的比例", direction="up", periods=["2025-01", "2025-02"],
            axes=["终端类型", "网络类型"], axis_columns=["terminal", "network"], hit_definition="dropped=1")
QUERY = request("compare_rate", sql="SELECT month AS period, session_id AS entity, dropped AS hit, "
                "terminal AS a, network AS b FROM connection")
A = request("test_factor", sample_id=1, axis="a", hypothesis="mix")
B = request("test_factor", sample_id=1, axis="b", hypothesis="mix")
DONE = {"content": "完成"}
BASE = QUESTION.split("先检验")[0]
CONDITIONAL = BASE + "先查终端，解释不了再查网络。"
REQUIRED = BASE + "先查终端类型，再查网络类型。"


class FactorPathTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.catalog = build(folder, "connections", database(True))
        self.strong = build(folder, "other", database(False))
        self.events = []

    async def investigate(self, question, *actions, strong=False):
        model = AsyncMock()
        model.chat.side_effect = [{"content": json.dumps(dict(decision="approve", task=TASK))},
                                  QUERY, *actions, APPROVED]
        catalog = self.strong if strong else self.catalog
        agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog))
        return await agent.run(question, on_event=self.events.append)

    async def test_skipped_first_step_can_be_corrected_and_replayed_evidence_is_checked(self):
        result = await self.investigate(QUESTION, B, A, B)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertEqual([e["arguments"]["axis"] for e in result.evidence[1:]], ["a", "b"])
        self.assertIn("missing_evidence", [e.data["code"] for e in self.events if e.kind == "tool.failed"])
        skipped = [result.evidence[0], result.evidence[2]]
        self.assertFalse(verify({"question": QUESTION}, skipped, set()).answer)

    async def test_conditional_second_step_is_required_only_after_weak_first_result(self):
        result = await self.investigate(CONDITIONAL, A, DONE, B)
        self.assertEqual((result.status, result.calls), ("completed", 3), result.answer)
        self.assertIn("missing_alternative", [e.data["code"] for e in self.events if e.kind == "verification.failed"])
        strong = await self.investigate(CONDITIONAL, A, strong=True)
        self.assertEqual((strong.status, strong.calls), ("completed", 2), strong.answer)
        self.assertFalse(verify({"question": CONDITIONAL}, [*strong.evidence, result.evidence[-1]], set()).answer)

    async def test_mandatory_second_step_cannot_be_omitted_after_a_strong_result(self):
        result = await self.investigate(REQUIRED, A, DONE, B, strong=True)
        self.assertEqual((result.status, result.calls), ("completed", 3), result.answer)
        self.assertFalse(verify({"question": REQUIRED}, result.evidence[:2], set()).answer)

    async def test_wrong_or_missing_first_axis_requires_new_plan(self):
        plan = adaptive_registry(self.catalog).planner
        for axes, columns in [(["网络类型"], ["network"]), (["网络类型", "终端类型"], ["network", "terminal"])]:
            task = dict(TASK, axes=axes, axis_columns=columns)
            ask = AsyncMock(return_value=json.dumps(dict(decision="approve", task=task)))
            with self.assertRaises(RepairablePlan):
                await plan(CONDITIONAL, [], {}, ask)
