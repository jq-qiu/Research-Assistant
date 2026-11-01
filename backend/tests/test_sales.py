"""销售调查必须随证据改道，且每个下钻维度与大盘独立对账。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.memory.session import Session
from app.olist.agent import PROMPT, olist_registry
from app.olist.report import verify_sales
from app.olist.investigation import Goal, plan
from app.olist.sales import EXAMPLE, effects, schedule
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.runtime.policy import Policy
from app.tools.base import NeedsInput
from tests.test_olist import APPROVED, SAMPLE, fixture


def goal(target="08", baseline=None):
    return {"content": json.dumps({"mode": "decline", "target": target, "baseline": baseline})}


def data(path, july, august):
    orders = [SAMPLE["orders"].splitlines()[0]]
    items = [SAMPLE["order_items"].splitlines()[0]]
    for month, prices in (("07", july), ("08", august)):
        for n, price in enumerate(prices):
            key = f"order{month}{n}"
            orders.append(f"{key},x,delivered,2018-{month}-03,,")
            if price is not None:
                items.append(f"{key},1,p,s,{price},0")
    return fixture(path, orders="\n".join(orders), order_items="\n".join(items),
                   products="product_id,product_category_name\np,kid's")


class SalesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.directory / "db.sqlite3"
        self.model = AsyncMock()
        self.events = []

    def agent(self, july, august, **kwargs):
        catalog = data(self.path, july, august)
        return Agent(self.model, olist_registry(catalog), PROMPT, **kwargs)

    async def test_explicit_month_overrides_model_guess_and_preserves_normal_sql(self):
        ask = AsyncMock(return_value=goal("2018-09", "2018-06")["content"])
        self.assertEqual((await plan("8 月销售额多少？", [], {}, ask))["mode"], "sql")
        ask.assert_not_awaited()
        scope = await plan("调查 2018 年八月销售额下降原因", [], {}, ask)
        self.assertEqual((scope["target"], scope["baseline"]), ("2018-08", None))
        self.assertEqual((await plan(EXAMPLE, [], {}, ask))["target"], "08")
        with self.assertRaises(NeedsInput):
            await plan("调查 2018 年 8 月比 7 月销售额下降原因", [], {}, ask)

    async def test_comparison_year_and_direction_are_grounded_in_user_input(self):
        for question, proposed, expected in (
            ("为什么2018年8月销售额比7月下降？", ("2018-08", "2017-07"), ("2018-08", "2018-07")),
            ("为什么2018年1月比12月销售额下降？", ("01", "2018-12"), ("2018-01", "2017-12")),
            ("为什么2018年8月比去年7月销售额下降？", ("08", "07"), ("2018-08", "2017-07")),
            ("相较于2017年7月，为什么2018年8月销售额下降？", ("08", "07"), ("2018-08", "2017-07")),
            ("调查8月比7月销售额下降原因", ("2017-08", "2016-07"), ("08", "07")),
        ):
            scope = await plan(question, [], {}, AsyncMock(return_value=goal(*proposed)["content"]))
            self.assertEqual((scope["target"], scope["baseline"]), expected)
        with self.assertRaises(NeedsInput):
            await plan("为什么2018年8月销售额比7月下降？", [], {},
                       AsyncMock(return_value=goal("07", "2018-08")["content"]))

    async def test_relative_months_and_explicit_year_win_over_history(self):
        ask = AsyncMock(return_value=goal("2018-09", "2018-06")["content"])
        for text, target, baseline in (
            ("2018 年 7 月比两个月前", "2018-07", "2018-05"),
            ("2018 年 1 月比 2 个月前", "2018-01", "2017-11"),
            ("2017 年八月同比", "2017-08", "2016-08"),
            ("2017 年八月", "2017-08", None),
        ):
            scope = await plan(f"为什么{text}销售额下降？", [{"content": EXAMPLE}], {}, ask)
            self.assertEqual((scope["target"], scope["baseline"]), (target, baseline))
        with self.assertRaises(NeedsInput):
            await plan("调查 8 月销售额同比和环比下降原因", [], {}, ask)
        scope = await plan("调查 8 月比两个月前销售额下降原因", [], {}, ask)
        self.assertEqual((scope["target"], scope["lag"]), ("08", 2))

    async def test_elliptical_followups_outlive_history_and_requery(self):
        header = SAMPLE["orders"].splitlines()[0]
        orders = [f"a{m},x,delivered,2017-{m:02d}-03,," for m in range(4, 9)]
        items = [f"a{m},1,p,s,{m},0" for m in range(4, 9)]
        catalog = fixture(self.path, orders="\n".join([header, *orders]),
                          order_items="\n".join([SAMPLE["order_items"].splitlines()[0], *items]))
        path = self.directory / "sessions.db"
        self.model.chat.side_effect = [goal(), APPROVED, APPROVED, APPROVED, APPROVED]
        for question, months in (("调查 2017 年 8 月销售额比两个月前下降原因", ["06", "08"]),
                                 ("那 7 月呢？", ["05", "07"]), ("那六月呢", ["04", "06"]),
                                 ("改成和 5 月比", ["05", "06"])):
            session = Session("连续追问", catalog.version, path)
            agent = Agent(self.model, olist_registry(catalog), PROMPT,
                          budget=Budget(max_history_pairs=1, max_history_chars=12), session=session)
            result = await agent.run(question)
            self.assertEqual((result.status, result.calls), ("completed", 1), (question, result.answer))
            rows = result.evidence[0]["data"]["rows"]
            self.assertEqual([r[0] for r in rows], [f"2017-{m}" for m in months])
        self.assertEqual(self.model.chat.await_count, 5)
        audit = json.loads(self.model.chat.await_args.args[0][1]["content"])
        self.assertEqual(audit["history"], [])
        self.assertEqual(audit["scope"]["target"], "2017-06")
        self.assertEqual(audit["scope"]["prior_period"], {"target": "2017-06", "baseline": "2017-04", "lag": 2})
        self.assertNotIn("prior_period", session.read(1)[2]["goal"])
        unrelated = await agent.run("这个月有多少订单？")
        self.assertEqual(unrelated.reason, "history_limit")
        memory = session.read(1)[2]
        self.assertFalse(memory["findings"]["sales_down"])
        self.assertNotIn("SELECT", str(memory))
        ask = AsyncMock()
        for question in ("那6月订单数呢", "7 月物流怎么样", "那 6 月 SP 州呢"):
            self.assertEqual((await plan(question, [], memory, ask))["mode"], "sql")
        ask.assert_not_awaited()
        # “改成和 5 月比”只指定这一次的比较，跨年换目标月时不能静默继承 2017-05。
        with self.assertRaises(NeedsInput) as pause:
            await plan("换成2018年7月", [], memory, ask)
        self.assertEqual(pause.exception.resume_scope["pending_goal"]["target"], "2018-07")
        resumed = await plan("同比", [], pause.exception.resume_scope, ask)
        self.assertEqual((resumed["target"], resumed["baseline"]), ("2018-07", "2017-07"))
        ask.assert_not_awaited()

    async def test_same_turn_can_change_both_target_and_comparison(self):
        memory = {"goal": {"mode": "decline", "target": "2018-07", "baseline": "2018-05", "lag": 2}}
        ask = AsyncMock()
        for question, months in (
            ("那么 6 月同比呢？", ("2018-06", "2017-06")),
            ("再看 2018 年 1 月比 2 月前", ("2018-01", "2017-11")),
            ("那 6 月和 3 月比呢？", ("2018-06", "03")),
            ("改为环比", ("2018-07", "2018-06")),
        ):
            scope = await plan(question, [], memory, ask)
            self.assertEqual((scope["target"], scope["baseline"]), months)
        ask.assert_not_awaited()
        with self.assertRaises(NeedsInput):
            await plan("为什么销售额比两个月前下降？", [], {}, AsyncMock(return_value=goal()["content"]))

    async def test_primary_factor_is_measured_against_net_decline(self):
        response = {"content": json.dumps({"mode": "decline", "target": "08",
                                          "hypotheses": ["volume", "order_value"]})}
        self.model.chat.side_effect = [response, APPROVED]
        result = await self.agent([100, 100, 100], [20, 20]).run("验证8月销售额下降是否主要因为订单量还是客单价")
        self.assertIn("订单量 — 贡献未达一半", result.answer)
        self.assertIn("客单价 — 支持", result.answer)
        self.model.chat.side_effect = [response, APPROVED]
        result = await self.agent([100], [110]).run("验证8月销售额下降是否主要因为订单量还是客单价")
        self.assertIn("变化前提不成立", result.answer)
        self.assertEqual(result.calls, 1)

    async def test_price_decline_then_offset_and_detail(self):
        self.model.chat.side_effect = [goal(), APPROVED]
        result = await self.agent([100, 100], [30, 30, 30]).run(EXAMPLE, on_event=self.events.append)
        self.assertEqual((result.status, result.calls, result.turns), ("completed", 5, 2))
        self.assertIn("下降 110.00", result.answer)
        self.assertIn("订单量贡献 +100.00，客单价贡献 -210.00", result.answer)
        self.assertIn("重点品类 kid's [5]", result.answer)
        self.assertIn("销量 2 → 3", result.answer)
        self.assertEqual([e.data["code"] for e in self.events if e.kind == "plan.revised"],
                         ["price_drop", "offset"])
        completed = next(e for e in self.events if e.kind == "plan.completed")
        self.assertTrue(all(s["status"] == "completed" for s in completed.data["steps"]))
        self.assertTrue(all("arguments" not in s for s in completed.data["steps"]))
        delivered = next(e for e in self.events if e.kind == "verification.passed")
        self.assertEqual(delivered.data["fact_sources"], ((1,), (2,), (3,), (4,), (5,)))
        audit = json.loads(self.model.chat.await_args.args[0][1]["content"])
        self.assertEqual(len(audit["results"]), 5)
        self.assertNotIn("SELECT ", str(audit))

    async def test_volume_only_uses_different_plan(self):
        self.model.chat.side_effect = [goal("2018-08", "07"), APPROVED]
        result = await self.agent([100, 100], [100]).run(EXAMPLE)
        self.assertEqual((result.status, result.calls), ("completed", 3))
        self.assertIn("降幅来自订单减少", result.answer)
        self.assertNotIn("品类", result.answer)
        self.assertIn("比较新老买家", result.answer)

    async def test_false_premise_stops_after_overview(self):
        self.model.chat.side_effect = [goal(), APPROVED]
        result = await self.agent([100], [110]).run(EXAMPLE)
        self.assertEqual((result.status, result.calls), ("completed", 1))
        self.assertIn("增长 10.00", result.answer)
        self.assertIn("未出现销售额下降", result.answer)

    async def test_missing_month_can_resume_and_replace_scope(self):
        self.model.chat.side_effect = [goal("09"), goal("08"), APPROVED]
        agent = self.agent([100], [120], checkpoint_dir=self.directory / "state")
        initial = await agent.run("为什么 9 月销售额下降？")
        self.assertEqual(initial.status, "needs_input")
        resumed = await agent.run("改为 8 月", resume_id=initial.run_id)
        self.assertEqual(resumed.status, "completed")
        self.assertEqual(len(resumed.evidence), 1)
        self.assertIn("增长 20.00", resumed.answer)

    async def test_missing_goods_does_not_become_a_decline(self):
        self.model.chat.side_effect = [goal()]
        result = await self.agent([100], [None]).run(EXAMPLE)
        self.assertEqual(result.status, "needs_input")
        self.assertIn("缺少商品明细", result.answer)

    async def test_call_limit_and_policy_still_apply(self):
        self.model.chat.side_effect = [goal(), goal()]
        result = await self.agent([100], [80], budget=Budget(max_calls=1)).run(EXAMPLE)
        self.assertEqual((result.status, result.reason), ("stopped", "call_limit"))
        result = await self.agent([100], [80], policy=Policy(frozenset())).run(EXAMPLE)
        self.assertEqual((result.status, result.reason), ("failed", "not_allowed"))
        self.assertFalse(result.evidence)

    def test_inconsistent_dimensions_and_unconcentrated_decline(self):
        scope = Goal(mode="decline", target="08").model_dump()
        facts = []
        def attach(rows):
            step = next(s for s in schedule(scope, facts, set()) if s["status"] == "ready")
            facts.append({"data": {"sql": step["arguments"]["sql"], "rows": rows}})

        attach([["2018-07", 3, 3, 600, 3, 1, 1, 3, 3, 600, 0, None],
                ["2018-08", 3, 3, 300, 3, 1, 1, 3, 3, 300, 0, None]])
        attach([[k, 200, 100, 1, 1, 600, 300] for k in "ABC"])
        self.assertEqual([s["id"] for s in schedule(scope, facts, set())], ["summary", "categories", "report"])
        self.assertTrue(verify_sales(scope, facts).answer)
        facts[-1]["data"]["rows"][0][-1] = 299
        self.assertEqual(verify_sales(scope, facts).code, "sales_mismatch")

    def test_rounding_reconciles_in_cents(self):
        a, b = effects([["2018-07", 3, 3, 100, 3], ["2018-08", 7, 7, 93, 7]])
        self.assertEqual((a, b, a+b), (133, -140, -7))
