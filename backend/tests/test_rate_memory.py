"""跨越历史截断后仍需按已确认的调查条件重新取证。"""

import json
from copy import deepcopy
from dataclasses import replace
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.memory.session import Session
from app.models.client import ModelError
from app.olist.adaptive import adaptive_prompt, adaptive_registry
from app.olist.rate_memory import follow_rate
from app.olist.population import Population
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
            await self.registry.planner("按刚才口径，只看买家州为广东", [], before[2], AsyncMock())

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

    async def test_probe_target_survives_followup(self):
        await self.start()
        memory = self.session.read(1)[2]
        memory["probe_required"] = True
        memory["rate_task"]["probe_target"] = "b"
        memory["rate_task"]["axes"] = ["状态", "州"]
        memory["rate_task"]["axis_columns"] = ["order_status", "customer_state"]
        scope = await self.registry.planner("那9月呢", [], memory, AsyncMock())
        task = scope["inputs"]["compare_rate"]
        self.assertEqual(task["probe_target"], "b")
        self.assertEqual(task["periods"], ["2018-08", "2018-09"])
        # 用户明确取消复查时，目标维度也应清空（避免残留误读）。
        off = await self.registry.planner("不用复查", [], memory, AsyncMock())
        self.assertFalse(off["inputs"]["compare_rate"]["carry"]["probe"])
        self.assertIsNone(off["inputs"]["compare_rate"]["probe_target"])

    async def test_compound_changes_apply_all_fields_without_planning_again(self):
        await self.start()
        memory = self.session.read(1)[2]
        before = deepcopy(memory)
        for question, periods, direction in [
            ("那9月呢，只看SP州，不用复查", ["2018-08", "2018-09"], "up"),
            ("按刚才口径，改成同比，只看SP州，改查下降", ["2017-08", "2018-08"], "down"),
            ("按刚才口径，改成同比、只看SP州、改查下降", ["2017-08", "2018-08"], "down"),
            ("9月呢，同比，只看SP州，不用复查", ["2017-09", "2018-09"], "up"),
            ("9月呢，跟8月比，只看SP州", ["2018-08", "2018-09"], "up"),
        ]:
            with self.subTest(question=question):
                ask = AsyncMock()
                scope = await self.registry.planner(question, [], memory, ask)
                task = scope["inputs"]["compare_rate"]
                self.assertEqual((task["periods"], task["direction"], task["buyer_state"]), (periods, direction, "SP"))
                if "不用复查" in question:
                    self.assertFalse(task["carry"]["probe"])
                ask.assert_not_awaited()
                self.assertEqual(memory, before)
        self.assertIsNone(follow_rate("只看SP州，按卖家评级调查", memory, populations=self.catalog.populations))
        self.assertIsNone(follow_rate("9月呢，10月呢，只看SP州", memory, populations=self.catalog.populations))
        for question in ("2018年9、10月", "9月、10月", "只看SP、RJ州"):
            self.assertIsNone(follow_rate(question, memory, populations=self.catalog.populations))
        for question in ("只看SP州，只看RJ州", "改查上升，改查下降", "不用复查，剔除重点组复查"):
            self.assertIsNone(follow_rate(question, memory, populations=self.catalog.populations))
        self.assertEqual(memory, before)
        for separator in ("，", "、"):
            for clauses in permutations(("改成同比", "只看SP州", "改查下降", "不用复查")):
                scope = await self.registry.planner(separator.join(clauses), [], memory, AsyncMock())
                task = scope["inputs"]["compare_rate"]
                self.assertEqual((task["periods"], task["direction"], task["buyer_state"], task["carry"]["probe"]),
                                 (["2017-08", "2018-08"], "down", "SP", False))

    async def test_compound_followup_survives_history_limit_and_failed_attempt(self):
        await self.start()
        for _ in range(4):
            result = await self.run_round("同口径再算一次", request("compare_rate", sql=SQL), APPROVED)
            self.assertEqual(result.status, "completed", result.answer)
        self.assertNotIn(FIRST, [q for q, _ in self.session.read(4)[1]])
        result = await self.run_round("按刚才口径，只看SP州，不用复查",
                                      request("compare_rate", sql=STATE_SQL), APPROVED)
        self.assertEqual((result.status, result.calls, result.turns), ("completed", 1, 2), result.answer)
        self.assertEqual(result.evidence[0]["data"]["rows"][1][1:3], [1, 0])
        before = self.session.read(4)
        self.assertEqual(before[2]["rate_task"]["buyer_state"], "SP")
        self.assertFalse(before[2]["probe_required"])
        failed = await self.run_round("取消地区筛选，改查下降", ModelError("暂不可用"))
        self.assertEqual(failed.reason, "model_error")
        self.assertEqual(self.session.read(4), before)

    async def test_pending_comparison_keeps_all_other_compound_changes(self):
        await self.start()
        memory = self.session.read(1)[2]
        memory["comparison"]["lag"] = None
        memory["probe_required"] = True
        before = deepcopy(memory)
        with self.assertRaises(NeedsInput) as pending:
            await self.registry.planner("那9月呢，只看SP州，不用复查", [], memory, AsyncMock())
        saved = pending.exception.resume_scope
        self.assertEqual(saved["rate_task"]["buyer_state"], "SP")
        self.assertFalse(saved["probe_required"])
        scope = await self.registry.planner("同比", [], saved, AsyncMock())
        task = scope["inputs"]["compare_rate"]
        self.assertEqual(task["periods"], ["2017-09", "2018-09"])
        self.assertEqual(task["buyer_state"], "SP")
        self.assertFalse(task["carry"]["probe"])
        self.assertEqual(memory, before)
        ask = AsyncMock()
        combined = await self.registry.planner("9月呢，改成同比，只看SP州，不用复查", [], memory, ask)
        self.assertEqual(combined["inputs"]["compare_rate"]["periods"], ["2017-09", "2018-09"])
        self.assertEqual(combined["inputs"]["compare_rate"]["buyer_state"], "SP")
        self.assertFalse(combined["inputs"]["compare_rate"]["carry"]["probe"])
        ask.assert_not_awaited()

    async def test_compound_clarification_resumes_with_all_conditions_on_real_checkpoint(self):
        folder = self.session.path.parent
        catalog = fixture(folder / "three-months.db",
                          orders=SAMPLE["orders"] + "\nc,x,delivered,2018-08-15,,\nd,y,delivered,2018-08-16,,"
                          "\ne,x,delivered,2018-09-15,,",
                          order_items=SAMPLE["order_items"] + "\nc,1,p,s,1.01,0.10\nd,1,p,s,1.01,0.10"
                          "\nd,2,p,s,1.01,0.10\ne,1,p,s,1.01,0.10",
                          customers="customer_id,customer_unique_id,customer_state\nx,u,SP\ny,v,RJ")
        session = Session("复合澄清", catalog.version, folder / "compound.db")
        agent = Agent(self.model, adaptive_registry(catalog), adaptive_prompt(catalog),
                      Budget(max_history_chars=20), session=session, checkpoint_dir=folder / "checkpoints")
        july_august = SQL + " AND substr(o.order_purchase_timestamp,1,7) IN ('2018-07','2018-08')"
        self.model.chat.side_effect = [PLAN, request("compare_rate", sql=july_august), APPROVED]
        first = await agent.run(FIRST.replace("8月环比", "8月比7月"))
        self.assertEqual(first.status, "completed", first.answer)
        before = session.read(4)
        self.assertIsNone(before[2]["comparison"]["lag"])
        calls = self.model.chat.await_count
        self.model.chat.side_effect = []
        pending = await agent.run("那9月呢，只看SP州，不用复查")
        self.assertEqual((pending.status, pending.calls), ("needs_input", 0), pending.answer)
        self.assertEqual(self.model.chat.await_count, calls)
        self.assertEqual(session.read(4), before)
        august_september = STATE_SQL + " AND substr(o.order_purchase_timestamp,1,7) IN ('2018-08','2018-09')"
        self.model.chat.side_effect = [request("compare_rate", sql=august_september), APPROVED]
        done = await agent.run("环比", resume_id=pending.run_id)
        self.assertEqual((done.status, done.calls), ("completed", 1), done.answer)
        memory = session.read(4)[2]
        self.assertEqual(memory["rate_task"]["periods"], ["2018-08", "2018-09"])
        self.assertEqual(memory["rate_task"]["buyer_state"], "SP")
        self.assertFalse(memory["probe_required"])
        self.assertEqual([row[1:3] for row in done.evidence[0]["data"]["rows"]], [[1, 0], [1, 0]])

    async def test_state_code_reply_resolves_only_a_pending_state_and_keeps_other_changes(self):
        await self.start()
        memory = self.session.read(1)[2]
        memory["comparison"]["lag"] = None
        before = deepcopy(memory)
        with self.assertRaises(NeedsInput) as pending:
            await self.registry.planner("那9月呢，只看买家州为广东，不用复查", [], memory, AsyncMock())
        scope = pending.exception.resume_scope
        self.assertTrue(scope["pending_buyer_state"])
        self.assertIn("pending_rate", scope)
        with self.assertRaises(NeedsInput) as cancelled:
            await self.registry.planner("取消地区筛选", [], scope, AsyncMock())
        self.assertNotIn("pending_buyer_state", cancelled.exception.resume_scope)
        self.assertIsNone(cancelled.exception.resume_scope["rate_task"]["buyer_state"])
        with self.assertRaises(NeedsInput) as partly_resolved:
            await self.registry.planner("环比", [], scope, AsyncMock())
        remaining = partly_resolved.exception.resume_scope
        self.assertNotIn("pending_rate", remaining)
        self.assertTrue(remaining["pending_buyer_state"])
        ask = AsyncMock()
        result = await self.registry.planner("sp", [], remaining, ask)
        task = result["inputs"]["compare_rate"]
        self.assertEqual(task["periods"], ["2018-08", "2018-09"])
        self.assertEqual(task["buyer_state"], "SP")
        self.assertFalse(task["carry"]["probe"])
        ask.assert_not_awaited()
        labelled = await self.registry.planner("SP州", [], remaining, AsyncMock())
        self.assertEqual(labelled["inputs"]["compare_rate"], task)
        both = await self.registry.planner("环比，SP", [], scope, AsyncMock())
        self.assertEqual(both["inputs"]["compare_rate"], task)
        self.assertIsNone(follow_rate("SP", memory, populations=self.catalog.populations))
        self.assertEqual(memory, before)

    async def test_state_clarification_resumes_from_checkpoint_without_losing_probe_choice(self):
        self.agent = replace(self.agent, checkpoint_dir=self.session.path.parent / "state-checkpoints")
        await self.start()
        before = self.session.read(4)
        self.model.chat.side_effect = []
        pending = await self.agent.run("只看买家州为广东，不用复查")
        self.assertEqual((pending.status, pending.calls), ("needs_input", 0), pending.answer)
        self.assertEqual(self.session.read(4), before)
        self.model.chat.side_effect = [request("compare_rate", sql=STATE_SQL), APPROVED]
        done = await self.agent.run("SP", resume_id=pending.run_id)
        self.assertEqual((done.status, done.calls), ("completed", 1), done.answer)
        self.assertEqual(done.run_id, pending.run_id)
        saved = self.session.read(4)[2]
        self.assertEqual(saved["rate_task"]["buyer_state"], "SP")
        self.assertFalse(saved["probe_required"])
        self.assertEqual(done.evidence[0]["data"]["rows"][1][1:3], [1, 0])

    async def test_unknown_filter_returns_to_planning_without_assuming_a_state(self):
        await self.start()
        memory = self.session.read(1)[2]
        before = deepcopy(memory)
        for question in ("只看退款订单", "只看广东", "只看卖家州为SP", "只看SP州，只看已取消订单"):
            with self.subTest(question=question):
                self.assertIsNone(follow_rate(question, memory, populations=self.catalog.populations))
                ask = AsyncMock(return_value=json.dumps({"decision": "clarify", "feedback": "请确认订单筛选条件。"}))
                with self.assertRaises(NeedsInput) as pending:
                    await self.registry.planner(question, [], memory, ask)
                ask.assert_awaited_once()
                payload = json.loads(ask.await_args.args[0][-1]["content"])
                self.assertEqual(payload["question"], question)
                self.assertEqual(payload["previous"]["rate_task"], memory["rate_task"])
                self.assertIsNone(pending.exception.resume_scope)
                self.assertEqual(memory, before)

    async def test_delivered_filter_refines_all_orders_and_preserves_other_constraints(self):
        plan = json.loads(PLAN["content"])
        plan["task"]["population"] = "all"
        all_sql = SQL.replace("t.items>1", "COALESCE(t.items,0)>1").replace(
            "WHERE o.order_status='delivered' AND t.items>0", "")
        question = FIRST.replace("已签收且有商品明细的订单", "全部订单")
        first = await self.run_round(question, {"content": json.dumps(plan)},
                                     request("compare_rate", sql=all_sql), APPROVED)
        self.assertEqual(first.status, "completed", first.answer)
        self.assertEqual(first.evidence[0]["data"]["rows"][1][1], 3)
        second = await self.run_round("只看已签收订单，不用复查",
                                      request("compare_rate", sql=all_sql + " WHERE o.order_status='delivered'"), APPROVED)
        self.assertEqual((second.status, second.calls, second.turns), ("completed", 1, 2), second.answer)
        self.assertEqual(second.evidence[0]["data"]["rows"][1][1], 2)
        self.assertEqual(self.session.read(1)[2]["rate_task"]["population"], "delivered")
        memory = self.session.read(1)[2]
        for population in ("delivered_items", "delivered_dates", "delivered_scores"):
            with self.subTest(population=population):
                memory["rate_task"]["population"] = population
                scope = await self.registry.planner("只看已签收订单", [], memory, AsyncMock())
                self.assertEqual(scope["inputs"]["compare_rate"]["population"], population)
        memory["rate_task"]["population"] = "all"
        other = {"all": Population("每张工单一行", "job", "month", "job_id")}
        self.assertIsNone(follow_rate("只看已签收订单", memory, populations=other))

    async def test_repeating_delivered_filter_keeps_items_population_through_execution(self):
        await self.start()
        result = await self.run_round("只看已签收订单，不用复查",
                                      request("compare_rate", sql=SQL), APPROVED)
        self.assertEqual((result.status, result.calls, result.turns), ("completed", 1, 2), result.answer)
        sample = result.evidence[0]["data"]
        self.assertEqual(sample["rows"][1][1:3], [2, 1])
        self.assertIn("有明细", sample["population"]["definition"])
        self.assertEqual(self.session.read(1)[2]["rate_task"]["population"], "delivered_items")

class ExtraDimensionMemoryTests(unittest.TestCase):
    def test_remember_keeps_after_the_fact_dimension(self):
        from app.olist.rate_memory import remember
        evidence = [
            {"name": "compare_rate", "arguments": {}, "data": {
                "comparison": {"baseline": "2025-01", "target": "2025-02", "lag": None},
                "factor_path": {"order": "free", "stop": "model"}, "probe_required": False,
                "confirmed": True, "rows": [("2025-01", 10, 2, "无"), ("2025-02", 10, 8, "无")]}},
            {"name": "test_factor", "arguments": {"sample_id": 1, "axis": "a", "hypothesis": "mix"},
             "data": {"sufficient": False}},
            {"name": "test_dimension", "arguments": {"sample_id": 1, "column": "order_status"},
             "data": {"sufficient": True}},
        ]
        scope = {"inputs": {"compare_rate": {"axes": ["州"]}}}
        memory = remember(scope, evidence)
        self.assertEqual([t.get("column") for t in memory["findings"]["tests"] if "column" in t],
                         ["order_status"])
        self.assertEqual(len(memory["findings"]["tests"]), 2)

