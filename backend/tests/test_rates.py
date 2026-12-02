"""比率调查核对用户假设、统计粒度和各组贡献。"""

from fractions import Fraction
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.memory.session import Session
from app.olist import rates
from app.olist.agent import PROMPT, olist_registry
from app.olist.investigation import explicit_direction, plan
from app.runtime.agent import Agent
from app.tools.base import NeedsInput
from tests.test_olist import APPROVED, SAMPLE, fixture


def goal(mode="late", direction="up", focus=None):
    return {"content": json.dumps({"mode": mode, "direction": direction, "target": "08", "focus": focus or []})}


class RateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.model = AsyncMock()

    def agent(self, lines, **changes):
        catalog = fixture(self.directory / "orders.db", orders="\n".join([SAMPLE["orders"].splitlines()[0], *lines]),
                          customers="customer_id,customer_unique_id,customer_state\nx,u,SP\ny,v,RJ\nz,u,RJ", **changes)
        return Agent(self.model, olist_registry(catalog), PROMPT,
                     session=Session("比率", catalog.version, self.directory / "session.db"))

    async def test_missing_direction_can_use_unambiguous_month_comparison(self):
        ask = AsyncMock(return_value=json.dumps({"mode": "repurchase", "target": "2018-05",
                                               "baseline": "03", "days": 45}))
        scope = await plan("为何 2018 年五月首购的用户，45 天复购率比三月低？", [], {}, ask)
        self.assertEqual((scope["direction"], scope["days"]), ("down", 45))
        for text in ("为何比三月高？", "较 2018-03 略高。", "比上个月更高的原因"):
            self.assertEqual(explicit_direction(text), "up")
        for text in ("并没有比三月低", "比三月高还是低", "比上月高吗？", "比三月高，比四月低",
                     "比三月低评分的订单", "比 3 月高峰期", "比四月如何？"):
            self.assertIsNone(explicit_direction(text))

    def deliveries(self):
        return self.agent([
            "earlier,x,delivered,2017-07-01,2017-07-04,2017-07-03",
            "a,x,delivered,2018-07-01,2018-07-04,2018-07-03",
            "b,x,delivered,2018-07-02,2018-07-03 15:00:00,2018-07-03",
            "c,y,delivered,2018-07-03,2018-07-03,2018-07-04",
            "d,x,delivered,2018-08-01,2018-08-05,2018-08-03",
            "e,y,delivered,2018-08-02,2018-08-04,2018-08-03",
            "f,y,delivered,2018-08-03,2018-08-03,2018-08-03",
            "g,y,delivered,2018-08-03,,2018-08-03",
            "h,y,canceled,2018-08-03,2018-08-05,2018-08-03",
        ])

    async def test_competing_hypotheses_drive_queries_and_get_distinct_verdicts(self):
        goal_data = {"mode": "late", "direction": "up", "target": "08",
                     "hypotheses": ["regions_mix", "regions_within", "basket_mix"]}
        self.model.chat.side_effect = [{"content": json.dumps(goal_data)}, APPROVED]
        agent = self.deliveries()
        result = await agent.run("验证 8 月延迟率上升是否主要来自州构成、州内比率或订单件数构成")
        self.assertEqual((result.status, result.calls), ("completed", 3), result.answer)
        self.assertIn("买家州构成 — 方向相反", result.answer)
        self.assertIn("州内比率 — 支持", result.answer)
        tests = agent.session.read(1)[2]["findings"]["tests"]
        self.assertEqual([t["source"] for t in tests], [2, 2, 3])
        self.assertTrue(all("value" not in t for t in tests))
        goal_data["hypotheses"] = ["volume"]
        with self.assertRaises(NeedsInput):
            await plan("为什么 8 月延迟率上升？", [], {}, AsyncMock(return_value=json.dumps(goal_data)))

    async def test_probe_requeries_and_reconciles_both_months(self):
        self.model.chat.side_effect = [goal(focus=["regions"]), APPROVED, APPROVED]
        agent = self.deliveries()
        await agent.run("调查 8 月物流延迟率为何上升，按买家州拆解")
        result = await agent.run("那剔除贡献最大的州后，趋势还成立吗？")
        self.assertEqual((result.status, result.calls), ("completed", 3), result.answer)
        self.assertIn("组 RJ 后，50.000% → 100.000%，趋势仍成立", result.answer)
        self.assertIn("1/2 → 1/1", result.answer)
        self.assertIn("比率变化来自样本数减少", result.answer)
        evidence = list(result.evidence)
        self.assertIn("s.regions<>'RJ'", evidence[2]["data"]["sql"])
        scope = {**agent.session.read(1)[2]["goal"], "baseline": "2018-07"}
        evidence[2]["data"]["rows"][1][2] = 0
        self.assertEqual(rates.verify(scope, evidence).code, "probe_mismatch")

    def test_dominant_group_triggers_automatic_probe(self):
        scope = {"mode": "late", "direction": "up", "focus": [], "target": "2018-08",
                 "lag": 1, "baseline": "2018-07"}
        evidence = [{"data": {"sql": rates.query(scope), "rows": [
            ["2018-07", 10, 4, 1, 1, 1, 3, 10, 4, 0, None], ["2018-08", 10, 5, 1, 1, 1, 3, 10, 5, 0, None]]}},
                    {"data": {"sql": rates.query(scope, "regions"), "rows": [["甲", 5, 1, 5, 4], ["乙", 5, 3, 5, 1]]}}]
        probe = rates.schedule(scope, evidence, set())[2]
        self.assertEqual((probe["id"], probe["depends_on"]), ("probe", ["regions"]))
        evidence.append({"data": {"sql": probe["arguments"]["sql"],
                                  "rows": [["2018-07", 5, 3, 1], ["2018-08", 5, 1, 1]]}})
        self.assertIn("趋势反转", rates.verify(scope, evidence).answer)

    async def test_explicit_recall_across_topics_uses_only_saved_goal(self):
        self.model.chat.side_effect = [goal(focus=["regions"]), APPROVED, APPROVED]
        agent = self.deliveries()
        first = await agent.run("调查 8 月延迟率为何上升，按买家州拆解")
        self.assertEqual(first.status, "completed")
        session = agent.session
        for i in range(1, 7):
            session.append(i, f"other-{i}", "普通查询", "其他话题的旧答案")
        self.assertEqual(session.read(4)[2], {})
        self.assertEqual(set(session.recall("late", 7)), {"goal"})
        self.assertEqual(session.recall("late", 0), {})
        self.assertEqual(Session("其他", session.version, session.path).recall("late", 7), {})
        self.assertEqual(Session(session.name, "其他版本", session.path).recall("late", 7), {})
        result = await agent.run("沿用之前的物流调查，按订单件数拆一下")
        self.assertEqual((result.status, result.calls), ("completed", 2), result.answer)
        self.assertIn("按订单件数分解", result.answer)
        self.assertIn("2018-08 比 2018-07", result.answer)
        self.assertNotIn("其他话题", str(self.model.chat.await_args))
        self.assertEqual(session.read(1)[0], 8)
        for question in ["恢复之前的复购调查，改为3月", "沿用之前的物流调查，只计算某些州"]:
            missing = await agent.run(question)
            self.assertEqual((missing.status, missing.calls), ("needs_input", 0))
        self.assertEqual(self.model.chat.await_count, 3)

    async def test_delivery_offset_and_reconciliation(self):
        self.model.chat.side_effect = [goal(), APPROVED]
        agent = self.deliveries()
        events = []
        result = await agent.run("查一下 2018 年 8 月物流延迟率为何上升？", on_event=events.append)
        self.assertEqual((result.status, result.calls), ("completed", 3), result.answer)
        self.assertEqual([e.data["code"] for e in events if e.kind == "plan.revised"],
                         ["rate_confirmed", "rate_offset"])
        self.assertIn("1/3（33.333%）→ 2/3（66.667%）", result.answer)
        self.assertIn("样本构成变化贡献 -16.667 个百分点，组内比率变化贡献 +50.000", result.answer)
        memory = agent.session.read(1)[2]
        self.assertTrue(memory["findings"]["direction_confirmed"])
        self.assertEqual((await plan("那七月呢？", [], memory, AsyncMock()))["mode"], "late")
        evidence = list(result.evidence)
        evidence[1]["data"]["rows"][0][1] += 1
        scope = {**memory["goal"], "baseline": None}
        self.assertEqual(rates.verify(scope, evidence).code, "rate_mismatch")

    async def test_repurchase_counts_buyers_only_once_at_exact_window_boundary(self):
        agent = self.agent([
            "a,x,delivered,2018-01-01 12:00:00,,",
            "b,z,delivered,2018-04-01 12:00:00,,",
            "c,y,delivered,2018-02-01 12:00:00,,",
            "d,y,delivered,2018-02-01 12:00:00,,",
            "e,y,delivered,2018-05-02 12:00:01,,",
            "f,y,canceled,2018-02-05 12:00:00,,",
            "g,z,delivered,2018-06-01 12:00:00,,",
        ])
        self.model.chat.side_effect = [goal("repurchase", "down"), APPROVED]
        result = await agent.run("调查 2018 年 2 月首购买家 90 天复购率下降原因")
        self.assertEqual(result.status, "completed", result.answer)
        self.assertIn("1/1（100.000%）→ 0/1（0.000%）", result.answer)
        self.assertIn(["SP", 1, 1, 0, 0], result.evidence[1]["data"]["rows"])
        with self.assertRaises(NeedsInput):
            await plan("为什么 2 月 30 天复购率下降", [], {}, AsyncMock(return_value=goal("repurchase")["content"]))

    async def test_thirty_day_window_is_persisted_and_used_for_cutoff_and_numerator(self):
        agent = self.agent(["a,x,delivered,2018-01-01,,", "b,y,delivered,2018-02-01,,",
                            "c,z,delivered,2018-01-31,,", "d,y,delivered,2018-03-04,,",
                            "e,z,delivered,2018-04-01,,"])
        self.model.chat.side_effect = [{"content": json.dumps(
            {"mode": "repurchase", "direction": "down", "days": 30})}, APPROVED]
        result = await agent.run("调查 2018 年 2 月 30 天复购率下降原因")
        self.assertEqual(result.status, "completed", result.answer)
        self.assertIn("1/1（100.000%）→ 0/1（0.000%）", result.answer)
        memory = agent.session.read(1)[2]
        self.assertEqual((await plan("那3月呢？", [], memory, AsyncMock()))["days"], 30)
        self.assertIn("30 天", memory["population"])

    async def test_incomplete_repurchase_window_stops_before_breakdown(self):
        agent = self.agent(["a,x,delivered,2018-06-01,,", "b,y,delivered,2018-07-01,,"])
        self.model.chat.side_effect = [goal("repurchase", "down")]
        result = await agent.run("调查 2018 年 7 月 90 天复购率为何下降")
        self.assertEqual((result.status, result.calls), ("needs_input", 1))
        self.assertIn("未覆盖完整观察期", result.answer)
        self.assertEqual(agent.session.read(1), (0, [], {}))

    async def test_retention_uses_calendar_month_across_years(self):
        agent = self.agent([
            "a,x,delivered,2017-12-31,,", "b,z,delivered,2018-01-01,,",
            "c,y,delivered,2018-01-01,,", "d,y,delivered,2018-01-31,,",
            "e,y,delivered,2018-03-01,,",
        ])
        self.model.chat.side_effect = [goal("retention", "down", ["basket"]), APPROVED]
        result = await agent.run("调查 2018 年 1 月次月留存率下降原因，按订单件数看")
        self.assertEqual((result.status, result.calls), ("completed", 2), result.answer)
        self.assertIn("2018-01 比 2017-12，次月留存率变化 -100.000", result.answer)
        self.assertIn("按订单件数分解", result.answer)

    async def test_retention_excludes_unfinished_next_month(self):
        agent = self.agent(["a,x,delivered,2018-05-31,,", "b,y,delivered,2018-06-30,,",
                            "c,z,delivered,2018-07-31,,"])
        self.model.chat.side_effect = [goal("retention", "down")]
        result = await agent.run("2018 年 6 月的次月留存率为什么降低了？")
        self.assertEqual((result.status, result.calls), ("needs_input", 1))
        self.assertIn("未覆盖完整观察期", result.answer)

    async def test_bad_review_uses_minimum_score_once_per_delivered_order(self):
        agent = self.agent([
            "a,x,delivered,2018-07-01,,", "b,y,delivered,2018-08-01,,",
            "c,y,delivered,2018-08-01,,", "d,y,canceled,2018-08-01,,",
            "e,x,delivered,2018-08-01,,", "f,y,delivered,2018-06-30,,",
        ], order_reviews="\n".join([SAMPLE["order_reviews"].splitlines()[0],
            "r1,a,4,2018-07-05,", "r2,b,5,2018-08-02,", "r3,b,2,2018-08-03,",
            "r4,d,1,2018-08-04,", "r5,e,3,2018-08-04,", "r6,f,1,2018-07-01,"]))
        self.model.chat.side_effect = [goal("bad_review"), APPROVED]
        result = await agent.run("调查8月差评率上升的原因")
        self.assertEqual(result.status, "completed", result.answer)
        self.assertIn("0/1（0.000%）→ 1/2（50.000%）", result.answer)
        self.assertIn("reviews", result.evidence[0]["data"]["tables"])

    async def test_wrong_direction_and_unsupported_dimensions(self):
        self.model.chat.side_effect = [goal(direction="down"), APPROVED]
        result = await self.deliveries().run("为什么 8 月延迟率下降了？")
        self.assertEqual((result.status, result.calls), ("completed", 1))
        self.assertIn("未出现预期的下降", result.answer)
        with self.assertRaises(NeedsInput):
            await plan("调查 8 月延迟率上升原因", [], {}, AsyncMock(return_value=goal(focus=["buyers"])["content"]))

    def test_new_and_disappearing_groups_have_no_invented_rate_effect(self):
        rows = [["2018-07", 5, 2, 1], ["2018-08", 4, 3, 1]]
        self.assertEqual(rates.components(rows, [["SP", 5, 2, 0, 0], ["RJ", 0, 0, 4, 3]]),
                         [("SP", Fraction(-2, 5), 0), ("RJ", Fraction(3, 4), 0)])
        self.assertEqual(rates.components(rows, [["SP", 5, 2, 0, 0], ["SP", 0, 0, 4, 3]]), [])
