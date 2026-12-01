"""自然改写、换维度追问和换话题分别走不同路径。"""

import json
import unittest
from unittest.mock import AsyncMock

from app.olist.investigation import plan
from app.tools.base import NeedsInput


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_direction_only_inferred_from_unambiguous_change(self):
        ask = AsyncMock(return_value='{"mode":"retention","target":"05"}')
        for q, direction in [("为什么5月新买家次月留存率下降了？", "down"), ("调查5月次月留存走高原因", "up")]:
            self.assertEqual((await plan(q, [], {}, ask))["direction"], direction)
        for q in ["调查5月留存率上升还是下降", "为什么5月留存没有下降", "调查5月留存率"]:
            with self.assertRaises(NeedsInput):
                await plan(q, [], {}, ask)

    async def test_alias_and_count_are_not_interchangeable(self):
        ask = AsyncMock(return_value=json.dumps({"mode": "late", "direction": "up"}))
        for q in ["为什么8月晚到的订单占比增加了？", "8月没能按时送达的比例怎么变高了？"]:
            scope = await plan(q, [], {}, ask)
            self.assertEqual(scope["mode"], "late")
            self.assertIn("K02", ask.await_args.args[0][1]["content"])
        with self.assertRaises(NeedsInput):
            await plan("8月为什么更多订单没能按时送达？", [], {}, ask)
        ask.return_value = '{"mode":"sql"}'
        self.assertEqual((await plan("为什么退款笔数多了？", [], {}, ask))["mode"], "sql")

    async def test_dimension_follow_replaces_previous_hypotheses_and_respects_new_topic(self):
        memory = {"goal": {"mode": "late", "direction": "up", "target": "2018-08", "baseline": "2018-06",
                           "lag": 2, "hypotheses": ["regions_mix"], "major": True}}
        ask = AsyncMock()
        for q, axis in [("那按订单件数拆一下呢？", "basket"), ("那换成按买家州看呢？", "regions")]:
            scope = await plan(q, [], memory, ask)
            self.assertEqual((scope["mode"], scope["focus"], scope["target"], scope["baseline"]),
                             ("late", [axis], "2018-08", "2018-06"))
            self.assertEqual(scope["hypotheses"], [])
            self.assertFalse(scope["major"])
        with self.assertRaises(NeedsInput):
            await plan("再按商品品类看", [], memory, ask)
        for q in ["那按订单件数统计订单数", "那只看 SP 州呢", "8 月客单价多少"]:
            self.assertEqual((await plan(q, [], memory, ask))["mode"], "sql")
        self.assertEqual(memory["goal"]["hypotheses"], ["regions_mix"])
        ask.assert_not_awaited()
