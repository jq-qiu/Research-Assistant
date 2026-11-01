"""两期订单比率也必须核对自然月覆盖，窗口敏感时不能继续归因。"""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.olist.adaptive import submit_when, verify
from app.olist.experiments import Sample, Test, experiment_tools
from app.tools.base import EvidenceContext, ToolError
from tests.test_olist import SAMPLE, fixture


def window_case(folder: Path):
    orders = [SAMPLE["orders"].splitlines()[0]]
    items = [SAMPLE["order_items"].splitlines()[0]]
    for i, (date, hit) in enumerate([
        ("07-01", True), ("07-31", False), ("07-31", False),
        ("08-01", True), ("08-19", False),
    ]):
        orders.append(f"k{i},x,delivered,2018-{date},,")
        for number in range(1, 3 if hit else 2):
            items.append(f"k{i},{number},p,s,1.00,0")
    catalog = fixture(folder / "data.db", orders="\n".join(orders), order_items="\n".join(items))
    question = ("2018年8月比7月，已签收且有商品明细的订单中多件订单占比上升了吗？"
                "商品件数大于1件，按买家州调查。")
    task = Sample(metric="多件订单占比", direction="up", periods=["2018-07", "2018-08"],
                  population="delivered_items", axes=["买家州"], axis_columns=["customer_state"],
                  hit_definition="商品件数大于1件",
                  sql="""SELECT substr(o.order_purchase_timestamp,1,7) AS period,o.order_id AS entity,
                    t.items>1 AS hit,c.customer_state AS a FROM orders o JOIN order_totals t USING(order_id)
                    JOIN customers c USING(customer_id) WHERE o.order_status='delivered' AND t.items>0""")
    return catalog, question, task


class AdaptiveCoverageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.catalog, self.question, self.task = window_case(folder)
        self.tools = experiment_tools(self.catalog)

    async def test_window_reversal_submits_summary_and_prevents_attribution(self):
        output = await self.tools[0].handler(self.task, EvidenceContext(self.question, ()))
        evidence = [dict(name="compare_rate", arguments=self.task.model_dump(), data=output.data)]
        window = output.data["window_check"]
        self.assertTrue(window["blocked"])
        self.assertEqual([r[:3] for r in window["rows"]], [["2018-07", 3, 1], ["2018-08", 2, 1]])
        self.assertTrue(submit_when({"question": self.question}, evidence))
        self.assertIn("暂停", output.summary)
        report = verify({"question": self.question}, evidence, set())
        self.assertEqual(report.code, "window_sensitive")
        self.assertIn("1/1 → 1/2，比率下降", report.answer)
        self.assertIn("+16.667 个百分点", report.answer)
        self.assertNotIn("贡献", report.answer)
        with self.assertRaisesRegex(ToolError, "窗口"):
            await self.tools[1].handler(Test(sample_id=1, axis="a", hypothesis="mix"),
                                        EvidenceContext(self.question, tuple(evidence)))
        broken = deepcopy(evidence)
        broken[0]["data"]["window_check"]["rows"][0][1] += 1
        self.assertFalse(verify({"question": self.question}, broken, set()).answer)

    async def test_window_blocked_checks_keep_all_four_entries(self):
        output = await self.tools[0].handler(self.task, EvidenceContext(self.question, ()))
        evidence = [dict(name="compare_rate", arguments=self.task.model_dump(), data=output.data)]
        report = verify({"question": self.question}, evidence, set())
        self.assertEqual(report.code, "window_sensitive")
        levels = {c["name"]: c["level"] for c in report.checks}
        self.assertEqual(levels["比较窗口"], "failed")
        self.assertEqual(levels["分组与复查对账"], "not_applicable")

    async def test_reversed_months_keep_window_profile_in_comparison_order(self):
        self.task.periods.reverse()
        self.question = self.question.replace("8月比7月", "7月比8月")
        output = await self.tools[0].handler(self.task, EvidenceContext(self.question, ()))
        self.assertTrue(output.data["window_check"]["blocked"])
        self.assertEqual([r[0] for r in output.data["window_check"]["rows"]], self.task.periods)
