"""订单的命中字段必须符合题意，即使错误字段恰好给出相同数值。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.olist.experiments import Sample, experiment_tools
from app.tools.base import EvidenceContext, ToolError
from tests.test_olist import SAMPLE, fixture


QUESTION = "2018年8月比7月，已签收且有商品明细的订单中，多件订单占比下降吗？商品件数大于1件。"
SQL = """SELECT substr(o.order_purchase_timestamp,1,7) AS period, o.order_id AS entity,
                t.items>1 AS hit, o.order_status AS a
         FROM orders o JOIN order_totals t USING(order_id)
         WHERE o.order_status='delivered' AND t.items>0"""


class OrderHitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        orders = SAMPLE["orders"] + "\nc,x,delivered,2018-08-15,,\nd,x,delivered,2018-08-16,,"
        items = SAMPLE["order_items"] + "\nc,1,p,s,1.01,0.10\nd,1,p,s,1.01,0.10\nd,2,p,s,1.01,0.10"
        self.catalog = fixture(folder / "data.db", orders=orders, order_items=items)
        self.compare = experiment_tools(self.catalog)[0]

    async def run_sample(self, sql=SQL, question=QUESTION, metric="多件订单占比", population="delivered_items"):
        spec = Sample(sql=sql, periods=["2018-07", "2018-08"], metric=metric, population=population,
                      axes=["状态"], direction="down")
        return await self.compare.handler(spec, EvidenceContext(question, ()))

    async def test_wrong_source_unit_population_and_grain_rejected_before_execution(self):
        with patch("app.olist.experiments.execute_sql") as run:
            for sql in [SQL.replace("t.items>1", "t.payments>1"),
                        SQL.replace("t.items>1", "t.items*100>1"),
                        SQL.replace("order_totals t", "(SELECT order_id,payments AS items FROM order_totals) t"),
                        SQL.replace("o.order_id AS entity", "o.customer_id AS entity")]:
                with self.subTest(sql=sql), self.assertRaises(ToolError):
                    await self.run_sample(sql)
            with self.assertRaisesRegex(ToolError, "单位"):
                await self.run_sample(question=QUESTION.replace("1件", "1笔"))
            with self.assertRaisesRegex(ToolError, "分母"):
                await self.run_sample(population="all")
            with self.assertRaisesRegex(ToolError, "分母"):
                await self.run_sample(question=QUESTION.replace("且有商品明细", ""))
            run.assert_not_called()

    async def test_swapped_join_cannot_reassign_hits_even_when_totals_match(self):
        wrong = SQL.replace("USING(order_id)", """ON t.order_id=CASE o.order_id
            WHEN 'c' THEN 'd' WHEN 'd' THEN 'c' ELSE o.order_id END""")
        with self.assertRaisesRegex(ToolError, "逐对象"):
            await self.run_sample(wrong)
        with self.assertRaisesRegex(ToolError, "恰好一行"):
            await self.run_sample(SQL.replace("WHERE", "JOIN order_items i ON i.order_id=o.order_id WHERE"))

    async def test_count_metrics_come_from_independent_order_totals(self):
        result = await self.run_sample(SQL.replace("t.items>1", "CASE WHEN 1<t.items THEN 1 ELSE 0 END"))
        self.assertEqual([row[1:3] for row in result.data["rows"]], [[1, 1], [2, 1]])
        self.assertEqual(result.data["hit_check"]["field"], "order_totals.items")
        result = await self.run_sample(SQL.replace("t.items>1", "COALESCE(t.payments,0)>1"),
                                       QUESTION.replace("多件", "多笔支付").replace("商品件数大于1件", "支付笔数大于1笔"),
                                       "多笔支付订单占比")
        self.assertEqual([row[1:3] for row in result.data["rows"]], [[1, 1], [2, 0]])
        self.assertEqual(result.data["hit_check"]["field"], "order_totals.payments")
