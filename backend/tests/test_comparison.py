"""按月偏移、固定基准和单次比较的追问与检查点恢复。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.memory.session import Session
from app.olist.agent import PROMPT, olist_registry
from app.olist.investigation import follow_goal, plan
from app.runtime.agent import Agent
from app.tools.base import NeedsInput
from tests.test_olist import SAMPLE, fixture


def memory(lag=None):
    return {"goal": {"mode": "late", "direction": "up", "target": "2018-08", "baseline": "2018-07",
                     "lag": lag, "hypotheses": ["basket_mix"], "focus": ["basket"], "major": True}}


class ComparisonTests(unittest.IsolatedAsyncioTestCase):
    async def test_month_and_group_are_changed_together(self):
        ask = AsyncMock()
        previous = memory(1)
        for question, base in (("那 6 月按州呢？", "2018-05"), ("那六月，按买家州看呢？", "2018-05"),
                               ("那6月同比按州拆解", "2017-06"), ("6月比两个月前按州看", "2018-04")):
            scope = await plan(question, [], previous, ask)
            self.assertEqual((scope["target"], scope["baseline"], scope["focus"]), ("2018-06", base, ["regions"]))
            self.assertFalse(scope["major"])
            self.assertEqual(scope["hypotheses"], [])
        self.assertEqual(previous, memory(1))
        with self.assertRaises(NeedsInput):
            await plan("那6月按品类看", [], previous, ask)
        for text in ("那6月只看SP州呢", "那6月按州统计支付额", "那6月只看SP州按件数呢"):
            self.assertEqual((await plan(text, [], previous, ask))["mode"], "sql")
        ask.assert_not_awaited()

    async def test_explicit_fixed_month_works_in_both_orders(self):
        for question in ("调查2018年8月物流延迟率上升，以后都跟7月比", "以后都跟7月比，调查2018年8月物流延迟率上升"):
            ask = AsyncMock(return_value=json.dumps({"mode": "late", "direction": "up", "target": "08", "baseline": "07"}))
            scope = await plan(question, [], {}, ask)
            self.assertEqual((scope["target"], scope["baseline"], scope["fixed_baseline"]), ("2018-08", "2018-07", True))
        with self.assertRaises(NeedsInput):
            await plan("调查2018年8月物流延迟率环比上升，以后都跟7月比", [], {}, ask)

    def test_fixed_anchor_does_not_slide_into_last_year(self):
        fixed = follow_goal("以后都跟7月比", memory(1))
        self.assertTrue(fixed["fixed_baseline"])
        self.assertIsNone(fixed["lag"])
        moved = follow_goal("2019年1月按州呢", {"goal": fixed})
        self.assertEqual((moved["target"], moved["baseline"]), ("2019-01", "2018-07"))
        with self.assertRaisesRegex(NeedsInput, "固定基准月"):
            follow_goal("那6月按州呢", {"goal": fixed})
        changed = follow_goal("那6月环比按州呢", {"goal": fixed})
        self.assertFalse(changed["fixed_baseline"])
        self.assertEqual((changed["baseline"], changed["lag"]), ("2018-05", 1))

    def test_one_off_comparison_can_resume_with_interval_or_date(self):
        previous = memory()
        previous["goal"]["baseline"] = "2018-06"
        with self.assertRaises(NeedsInput) as pause:
            follow_goal("那5月按州呢", previous)
        pending = pause.exception.resume_scope
        for reply, base, lag in (("按上次间隔", "2018-03", 2), ("同比", "2017-05", 12),
                                 ("2018年1月", "2018-01", None), ("跟3月比", "03", None)):
            goal = follow_goal(reply, pending)
            self.assertEqual((goal["target"], goal["baseline"], goal["lag"]), ("2018-05", base, lag))
            self.assertEqual(goal["focus"], ["regions"])
        self.assertEqual(previous["goal"]["focus"], ["basket"])

    async def test_checkpoint_keeps_pending_time_and_dimension_out_of_session(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        orders = [SAMPLE["orders"].splitlines()[0], "a,x,delivered,2018-05-01,2018-05-01,2018-05-03",
                  "b,y,delivered,2018-06-01,2018-06-04,2018-06-03"]
        catalog = fixture(folder / "orders.db", orders="\n".join(orders))
        session = Session("比较", catalog.version, folder / "session.db")
        session.append(0, "prior", "8月比7月", "已核实", memory())
        model = AsyncMock()

        def agent():
            return Agent(model, olist_registry(catalog, semantic_review=False), PROMPT,
                         session=session, checkpoint_dir=folder)

        paused = await agent().run("那6月按州呢")
        self.assertEqual((paused.status, paused.calls), ("needs_input", 0))
        self.assertEqual(session.read(1)[2], memory())
        result = await agent().run("环比", resume_id=paused.run_id)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertIn("2018-06 比 2018-05", result.answer)
        self.assertIn("按买家州分解", result.answer)
        revision, _, saved = session.read(1)
        self.assertEqual((revision, saved["goal"]["target"], saved["goal"]["focus"]), (2, "2018-06", ["regions"]))
        self.assertNotIn("pending_goal", saved)
        model.chat.assert_not_awaited()
