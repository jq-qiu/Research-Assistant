"""跨越历史截断后仍需按已确认的调查条件重新取证。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.memory.session import Session
from app.models.client import ModelError
from app.olist.adaptive import adaptive_prompt, adaptive_registry
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.tools.base import NeedsInput
from tests.test_olist import APPROVED, SAMPLE, fixture
from tests.test_order_hit import QUESTION, SQL
from tests.test_semantic import request


TASK = dict(metric="多件订单占比", direction="up", periods=["2018-07", "2018-08"],
            population="delivered_items", axes=["状态"], axis_columns=["order_status"],
            hit_definition="商品件数大于1件")
PLAN = {"content": json.dumps({"decision": "approve", "task": TASK})}
FIRST = QUESTION.replace("下降", "上升").replace("8月比7月", "8月环比") + "按状态检验。"
STATE_SQL = SQL + " AND o.customer_id IN (SELECT customer_id FROM customers WHERE customer_state='SP')"


class RateMemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        orders = SAMPLE["orders"] + "\nc,x,delivered,2018-08-15,,\nd,y,delivered,2018-08-16,,"
        items = SAMPLE["order_items"] + "\nc,1,p,s,1.01,0.10\nd,1,p,s,1.01,0.10\nd,2,p,s,1.01,0.10"
        self.catalog = fixture(folder / "olist.db", orders=orders, order_items=items,
                               customers="customer_id,customer_unique_id,customer_state\nx,u,SP\ny,v,RJ")
        self.session = Session("连续调查", self.catalog.version, folder / "session.db")
        self.registry = adaptive_registry(self.catalog)
        self.model = AsyncMock()
        self.agent = Agent(self.model, self.registry, adaptive_prompt(self.catalog), Budget(max_history_chars=20),
                           session=self.session)

    async def run_round(self, question, *steps):
        self.model.chat.side_effect = steps
        return await self.agent.run(question)

    async def start(self):
        result = await self.run_round(FIRST, PLAN, request("compare_rate", sql=SQL), APPROVED)
        self.assertEqual(result.status, "completed", result.answer)

    async def test_long_session_filter_override_and_recalculation(self):
        await self.start()
        filtered = await self.run_round("按刚才口径，只看SP州", request("compare_rate", sql=SQL),
                                        request("compare_rate", sql=STATE_SQL), APPROVED)
        self.assertEqual((filtered.status, filtered.calls), ("completed", 2), filtered.answer)
        self.assertEqual(filtered.evidence[0]["data"]["rows"][1][1:3], [1, 0])
        for _ in range(4):
            result = await self.run_round("沿用上次口径再算一次", request("compare_rate", sql=STATE_SQL), APPROVED)
            self.assertEqual((result.status, result.calls, result.turns), ("completed", 1, 2), result.answer)
        revision, pairs, memory = self.session.read(4)
        self.assertEqual(revision, 6)
        self.assertNotIn(FIRST, [q for q, _ in pairs])
        self.assertEqual(memory["rate_task"]["population"], "delivered_items")
        self.assertEqual(memory["rate_task"]["buyer_state"], "SP")
        self.assertEqual(memory["comparison"]["lag"], 1)
        self.assertNotIn("SELECT", json.dumps(memory))
        result = await self.run_round("取消地区筛选", request("compare_rate", sql=SQL), APPROVED)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertEqual(result.evidence[0]["data"]["rows"][1][1:3], [2, 1])
        self.assertIsNone(self.session.read(4)[2]["rate_task"]["buyer_state"])

    async def test_explicit_changes_and_failed_turn_do_not_overwrite_memory(self):
        await self.start()
        before = self.session.read(4)
        for question, periods, direction in [
            ("那9月呢", ["2018-08", "2018-09"], "up"),
            ("改成同比", ["2017-08", "2018-08"], "up"),
            ("改查下降", ["2018-07", "2018-08"], "down"),
        ]:
            scope = await self.registry.planner(question, [], before[2], AsyncMock())
            task = scope["inputs"]["compare_rate"]
            self.assertEqual((task["periods"], task["direction"]), (periods, direction))
        failed = await self.run_round("只看SP州", ModelError("暂不可用"))
        self.assertEqual(failed.reason, "model_error")
        self.assertEqual(self.session.read(4), before)
        with self.assertRaises(NeedsInput):
            await self.registry.planner("按刚才口径，只看广东", [], before[2], AsyncMock())

    async def test_pending_month_and_branch_survive_clarification(self):
        await self.start()
        memory = self.session.read(1)[2]
        memory["comparison"]["lag"] = None
        memory["probe_required"] = True
        memory["factor_path"] = {"order": "first", "stop": "major_mix"}
        memory["rate_task"].update(axes=["状态", "州"], axis_columns=["order_status", "customer_state"])
        with self.assertRaises(NeedsInput) as pending:
            await self.registry.planner("那9月呢", [], memory, AsyncMock())
        restored = await self.registry.planner("同比", [], pending.exception.resume_scope, AsyncMock())
        task = restored["inputs"]["compare_rate"]
        self.assertEqual(task["periods"], ["2017-09", "2018-09"])
        self.assertEqual(restored["factor_path"], memory["factor_path"])
        self.assertTrue(task["carry"]["probe"])
        changed = await self.registry.planner("不用复查", [], memory, AsyncMock())
        self.assertFalse(changed["inputs"]["compare_rate"]["carry"]["probe"])
