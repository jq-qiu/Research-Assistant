"""用合成订单检验自主选维度、补证、停止条件和口径隔离。"""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.olist.adaptive import adaptive_prompt, adaptive_registry, verify
from app.olist.experiments import Sample, sample_sql
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.tools.base import ToolError
from tests.test_olist import APPROVED, SAMPLE, fixture
from tests.test_semantic import request


SPEC = dict(metric="取消率", direction="up", periods=["2018-01", "2018-02"], axes=["州", "买家类型"],
            sql="""SELECT substr(order_purchase_timestamp,1,7) AS period, o.order_id AS entity,
                order_status='canceled' AS hit, customer_state AS a,
                CASE WHEN o.customer_id='x' THEN '首批' ELSE '其他' END AS b
                FROM orders o JOIN customers c USING(customer_id)""")
COMPARE = request("compare_rate", **SPEC)
GROUP = request("test_factor", sample_id=1, axis="a", hypothesis="mix")
PROBE = request("probe_driver", test_id=2)
DONE = {"content": "完成"}


class AdaptiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory()))
        orders = [SAMPLE["orders"].splitlines()[0]]
        for i, (period, buyer, status) in enumerate([
            ("01", "x", "delivered"), ("01", "x", "delivered"), ("01", "y", "canceled"),
            ("01", "y", "delivered"), ("02", "x", "canceled"), ("02", "x", "canceled"),
            ("02", "y", "delivered"), ("02", "y", "delivered")]):
            orders.append(f"k{i},{buyer},{status},2018-{period}-08,,")
        self.catalog = fixture(path / "data.db", orders="\n".join(orders),
                               customers="customer_id,customer_unique_id,customer_state\nx,u,O'B\ny,v,RJ")
        self.model = AsyncMock()
        self.events = []

    async def run_steps(self, *replies, question="调查取消率上升，剔除重点组复查", limit=12, turns=8):
        self.model.chat.side_effect = replies
        agent = Agent(self.model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog),
                      Budget(max_calls=limit, max_turns=turns))
        return await agent.run(question, on_event=self.events.append)

    async def test_hypothesis_refuted_then_another_axis_and_probe(self):
        other = request("test_factor", sample_id=1, axis="b", hypothesis="within")
        result = await self.run_steps(COMPARE, GROUP, other, PROBE, DONE, APPROVED)
        self.assertEqual((result.status, result.calls), ("completed", 4), result.answer)
        self.assertIn("按州检验样本构成变化，结果为没有贡献", result.answer)
        self.assertIn("按买家类型检验组内比率变化，结果为与总变化同向", result.answer)
        self.assertIn("剔除 O'B 后趋势反转", result.answer)
        self.assertIn("O''B", result.evidence[-1]["data"]["sql"])
        self.assertIn("样本数 2 · 命中数 0", result.answer)
        self.assertEqual([e.data["fact_sources"] for e in self.events if e.kind == "verification.passed"],
                         [((1,), (2,), (3,), (4,))])
        facts = deepcopy(result.evidence)
        for index, col in ((0, 4), (1, 1), (3, 2)):
            broken = deepcopy(facts)
            broken[index]["data"]["rows"][0][col] += 1
            self.assertFalse(verify({"question": "复查"}, broken, set()).answer)

    async def test_premature_delivery_must_collect_real_evidence(self):
        result = await self.run_steps(COMPARE, DONE, GROUP, DONE, PROBE, DONE, APPROVED)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertEqual([e.data["code"] for e in self.events if e.kind == "verification.failed"],
                         ["missing_test", "missing_probe"])

    async def test_false_premise_stops_without_a_probe(self):
        result = await self.run_steps(request("compare_rate", **dict(SPEC, direction="down")), DONE, APPROVED,
                                      question="取消率下降吗？如果成立，剔除最大组。")
        self.assertEqual((result.status, result.calls), ("completed", 1), result.answer)
        self.assertIn("未出现预期的下降", result.answer)

    async def test_duplicate_entities_and_invalid_flags_cannot_reach_report(self):
        for sql in (SPEC["sql"].replace("o.order_id", "o.customer_id"),
                    SPEC["sql"].replace("order_status='canceled'", "2")):
            result = await self.run_steps(request("compare_rate", **dict(SPEC, sql=sql)), DONE)
            self.assertFalse(result.evidence)
            self.assertEqual(result.status, "failed")
        result = await self.run_steps(COMPARE, DONE, question="比较2018年2月和3月的取消率")
        self.assertFalse(result.evidence)

    async def test_replacement_invalidates_previous_tests(self):
        new = request("compare_rate", **dict(SPEC, metric="取消订单比例"))
        result = await self.run_steps(COMPARE, GROUP, new, PROBE,
                                      request("test_factor", sample_id=3, axis="a", hypothesis="within"),
                                      request("probe_driver", test_id=4), DONE, APPROVED)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertIn("[3]", result.answer)
        self.assertNotIn("[1]", result.answer)
        self.assertEqual([e.data["code"] for e in self.events if e.kind == "tool.failed"], ["missing_evidence"])

    async def test_limits_cannot_be_bypassed_by_extra_probe(self):
        result = await self.run_steps(COMPARE, GROUP, PROBE, limit=2)
        self.assertEqual((result.status, result.reason, result.calls), ("stopped", "call_limit", 2))

    async def test_explicit_threshold_submits_but_does_not_skip_required_probe(self):
        compare = request("compare_rate", **dict(SPEC, stop_when="major_within"))
        result = await self.run_steps(compare, GROUP, APPROVED, question="找到主要的组内因素就停止")
        self.assertEqual((result.status, result.calls, result.turns), ("completed", 2, 3))
        self.assertIn("组内变化达到主要因素判据", result.answer)
        result = await self.run_steps(compare, GROUP, PROBE, DONE, APPROVED)
        self.assertEqual((result.status, result.calls), ("completed", 3))

    async def test_weak_factor_must_not_end_early(self):
        compare = request("compare_rate", **dict(SPEC, stop_when="major_mix"))
        other = request("test_factor", sample_id=1, axis="b", hypothesis="mix")
        result = await self.run_steps(compare, GROUP, DONE, other, DONE, APPROVED, question="寻找起主要作用的构成因素")
        self.assertEqual(result.status, "completed", result.answer)
        self.assertIn("样本构成未达到主要因素判据", result.answer)
        self.assertIn("missing_alternative", [e.data["code"] for e in self.events if e.kind == "verification.failed"])

    async def test_malformed_review_is_retried_once_only_with_budget(self):
        malformed = {"content": "{}"}
        summary = request("compare_rate", **dict(SPEC, direction="down"))
        result = await self.run_steps(summary, DONE, malformed, APPROVED)
        self.assertEqual((result.status, result.turns, result.calls), ("completed", 4, 1))
        self.assertEqual(sum(e.kind == "verification.retry" for e in self.events), 1)
        for turns in (3, 4, 8):
            result = await self.run_steps(summary, DONE, malformed, malformed, turns=turns)
            self.assertEqual((result.reason, result.turns), ("invalid_verdict", min(turns, 4)))
        clarification = {"content": '{"decision":"clarify","feedback":"请明确范围"}'}
        result = await self.run_steps(summary, DONE, clarification)
        self.assertEqual((result.status, result.turns), ("needs_input", 3))

    def test_sample_shape_and_identity(self):
        for sql in (SPEC["sql"] + " LIMIT 3", SPEC["sql"] + "; DELETE FROM orders",
                    SPEC["sql"].replace("customer_state AS a", "o.customer_id AS a"),
                    SPEC["sql"].replace(" AS hit", " AS mistake")):
            with self.assertRaises(ToolError):
                sample_sql(Sample(**dict(SPEC, sql=sql)), self.catalog)
