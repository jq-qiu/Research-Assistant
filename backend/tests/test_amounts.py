"""金额的调度、模型审查与规则审查均须遵守订单粒度。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.olist.agent import PROMPT, execute_sql, olist_registry, verify_results
from app.olist.amounts import amount_problem
from app.olist.catalog import AMOUNTS, TABLES, amount_rules
from app.runtime.agent import Agent
from tests.test_olist import APPROVED, fixture
from tests.test_semantic import request


BAD = """SELECT COUNT(DISTINCT order_id) AS 订单数, SUM(price_cents) AS 商品额,
         SUM(payment_value_cents) AS 支付额 FROM order_items JOIN payments USING(order_id)"""
GOOD = """SELECT COUNT(*) AS 订单数, SUM(goods_cents) AS 商品额, SUM(paid_cents) AS 支付额
          FROM order_totals WHERE items IS NOT NULL AND payments IS NOT NULL"""


class AmountTests(unittest.IsolatedAsyncioTestCase):
    def test_declared_amounts_match_actual_columns(self):
        for amount in AMOUNTS:
            self.assertIn(amount.detail, TABLES[amount.table].columns)
            self.assertIn(amount.total, TABLES["order_totals"].columns)
            self.assertIn(amount.total, amount_rules())

    def test_repeated_amounts_blocked_across_projections(self):
        for sql in (
            BAD,
            "SELECT total(p.payment_value_cents) FROM payments p, order_items i WHERE p.order_id=i.order_id",
            "SELECT avg(t.freight_cents) FROM order_totals t LEFT JOIN reviews r USING(order_id)",
            "SELECT SUM(DISTINCT goods_cents) FROM order_totals",
            "SELECT SUM(t.paid_cents) FROM order_totals t JOIN payments p USING(order_id) WHERE t.payments=1 OR t.items=1",
            """WITH q AS (SELECT * FROM order_items JOIN reviews USING(order_id))
               SELECT SUM(q.freight_value_cents) FROM q""",
            """WITH q AS (SELECT order_id, SUM(payment_value_cents) AS paid FROM payments GROUP BY 1)
               SELECT ROUND(SUM(q.paid)/100.0,2) FROM q JOIN order_items USING(order_id)""",
            """SELECT SUM(v) FROM (SELECT CASE WHEN payment_type='voucher' THEN payment_value_cents END AS v
               FROM payments p JOIN order_items i ON i.order_id=p.order_id)""",
            """SELECT order_id, SUM(i.price_cents) FROM order_items i JOIN payments USING(order_id)
               GROUP BY order_id""",
        ):
            with self.subTest(sql=sql):
                self.assertIn("order_totals", amount_problem({"sql": sql}))

    def test_safe_queries_keep_their_grain(self):
        for sql in (
            GOOD,
            "SELECT COUNT(DISTINCT order_id) FROM payments JOIN order_items USING(order_id)",
            "SELECT SUM(price_cents) FROM order_items JOIN products USING(product_id) JOIN orders USING(order_id)",
            "SELECT SUM(p.payment_value_cents) FROM payments p WHERE EXISTS (SELECT 1 FROM order_items i WHERE i.order_id=p.order_id)",
            "SELECT SUM(paid_cents) FROM order_totals t JOIN payments p USING(order_id) WHERE t.payments=1",
            """SELECT AVG(t.paid_cents) FROM order_totals t JOIN payments p ON t.order_id=p.order_id
               WHERE t.payments=1 AND p.payment_type='credit_card'""",
            """WITH p AS (SELECT order_id, SUM(payment_value_cents) paid FROM payments GROUP BY order_id),
                    i AS (SELECT order_id, SUM(price_cents) goods FROM order_items GROUP BY 1)
               SELECT SUM(paid),SUM(goods) FROM p JOIN i USING(order_id)""",
            """SELECT SUM(price_cents) FROM order_items JOIN
               (SELECT DISTINCT order_id FROM reviews) r USING(order_id)""",
            """SELECT SUM(paid_cents) FROM order_totals -- JOIN payments USING(order_id)""",
        ):
            with self.subTest(sql=sql):
                self.assertEqual(amount_problem({"sql": sql}), "")

    def test_allocation_requires_user_intent_and_unrelated_catalog_is_independent(self):
        scope = {"mode": "sql", "question": "按商品品类统计支付总额"}
        evidence = [{"data": {"sql": BAD, "rows": [[1, 642, 680]], "columns": ["订单数", "商品额", "支付额"]},
                     "summary": "合计"}]
        self.assertIn("分摊", verify_results(scope, evidence).clarification)
        self.assertEqual(verify_results(scope, evidence, olist=False).code, "sql_result")
        scope["question"] = "按商品品类统计商品额"
        self.assertEqual(verify_results(scope, evidence).code, "repeated_amount")

    async def test_wrong_totals_cannot_reach_model_approval(self):
        directory = self.enterContext(TemporaryDirectory())
        catalog = fixture(Path(directory) / "orders.db")
        self.assertEqual(execute_sql(catalog, BAD)["rows"], [[1, 642, 680]])
        model = AsyncMock()
        model.chat.side_effect = [
            request("execute_sql", sql=BAD, purpose="明细直接关联"), {"content": "完成"},
            request("execute_sql", sql=GOOD, purpose="整单汇总"), {"content": "完成"}, APPROVED,
        ]
        events = []
        result = await Agent(model, olist_registry(catalog), PROMPT).run(
            "统计有商品和支付的订单数、商品额和支付额", on_event=events.append)
        self.assertEqual((result.status, result.calls), ("completed", 2), result.answer)
        self.assertEqual([e.data["code"] for e in events if e.kind == "verification.failed"], ["repeated_amount"])
        self.assertEqual(result.evidence[-1]["data"]["rows"], [[1, 321, 340]])
        self.assertIn("[2] 整单汇总", result.answer)
        self.assertNotIn("642", result.answer)
