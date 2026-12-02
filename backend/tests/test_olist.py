"""使用小型合成订单验证多表导入、隔离、纠错和结果交付。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock
from zipfile import ZipFile

from app.olist.agent import PROMPT, execute_sql, olist_registry, single_total, wrong_column_order
from app.olist.catalog import load_catalog
from app.olist.prepare import prepare
from app.runtime.agent import Agent
from app.tools.base import ToolError
from tests.test_semantic import request


SAMPLE = {
    "orders": "order_id,customer_id,order_status,order_purchase_timestamp,order_delivered_customer_date,"
              "order_estimated_delivery_date\na,x,delivered,2018-07-02,,2018-07-03\nb,y,canceled,2018-08-03,,",
    "order_items": "order_id,order_item_id,product_id,seller_id,price,freight_value\n"
                   "a,1,p,s,1.01,0.10\na,2,p,s,2.20,0.09",
    "order_payments": "order_id,payment_sequential,payment_type,payment_installments,payment_value\n"
                      "a,1,voucher,1,1.00\na,2,credit_card,2,2.40",
    "order_reviews": "review_id,order_id,review_score,review_answer_timestamp,review_comment_message\n"
                     "r,a,4,2018-07-06,不应读入原文",
    "customers": "customer_id,customer_unique_id,customer_state\nx,u,SP\ny,u,SP",
    "products": "product_id,product_category_name\np,",
    "sellers": "seller_id,seller_state\ns,RJ",
}
APPROVED = {"content": json.dumps({"decision": "approve", "feedback": ""})}
TOTAL = "SELECT SUM(paid_cents) AS 支付分 FROM orders JOIN order_totals USING(order_id)"


def fixture(path: Path, **changes):
    source = path.with_suffix(".zip")
    with ZipFile(source, "w") as archive:
        for name, data in (SAMPLE | changes).items():
            archive.writestr(f"olist_{name}_dataset.csv", data)
    prepare(source, path)
    return load_catalog(path)


class OlistTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "orders.sqlite3"
        self.catalog = fixture(self.path)

    def test_order_grain_and_missing(self):
        fact = execute_sql(self.catalog, "SELECT order_id,goods_cents,freight_cents,paid_cents,items,payments "
                           "FROM order_totals ORDER BY order_id")
        self.assertEqual(fact["rows"], [["a", 321, 19, 340, 2, 2], ["b", None, None, None, None, None]])
        self.assertEqual(execute_sql(self.catalog, TOTAL)["rows"], [[340]])
        inflated = execute_sql(self.catalog, "SELECT SUM(payment_value_cents) AS 多计 "
                               "FROM order_items JOIN payments USING(order_id)")
        self.assertEqual(inflated["rows"], [[680]])
        self.assertNotIn("review_comment_message", self.catalog.describe()["reviews"]["columns"])

    def test_one_credit_card_line_is_not_one_payment(self):
        # 同一张订单有一笔信用卡和一笔优惠券，不能计入单笔信用卡订单。
        rows = execute_sql(self.catalog, """
            SELECT COUNT(*) AS credit_lines, SUM(t.payments=1) AS single_payment_orders
            FROM payments p JOIN order_totals t USING(order_id) WHERE p.payment_type='credit_card'
        """)["rows"]
        self.assertEqual(rows, [[1, 0]])

    def test_bad_import_does_not_replace_snapshot(self):
        with self.assertRaises(ValueError):
            fixture(self.path, order_items=SAMPLE["order_items"].replace("1.01", "1.019"))
        self.assertEqual(self.catalog, load_catalog(self.path))
        updated = fixture(self.path, order_items=SAMPLE["order_items"].replace("1.01", "1.02"))
        self.assertNotEqual(updated.version, self.catalog.version)
        with self.assertRaisesRegex(ToolError, "版本"):
            execute_sql(self.catalog, TOTAL)

    def test_only_bounded_read_queries(self):
        for sql in ("DELETE FROM orders", "SELECT * FROM orders; DELETE FROM orders",
                    "WITH q AS (SELECT 1) UPDATE orders SET order_status='x'",
                    "SELECT * FROM manifest", "SELECT * FROM sqlite_schema",
                    "SELECT * FROM pragma_table_info('orders')", "SELECT randomblob(2) FROM orders",
                    "SELECT 99", "SELECT 1 AS n, 2 AS n FROM orders",
                    "SELECT a.order_id FROM orders a,orders b,orders c,orders d,orders e"):
            with self.subTest(sql=sql), self.assertRaises(ToolError):
                execute_sql(self.catalog, sql)
        self.assertEqual(execute_sql(self.catalog, "SELECT COUNT(*) FROM orders")["rows"], [[2]])

    async def test_replan_replaces_incorrect_answer_and_keeps_evidence(self):
        model = AsyncMock()
        model.chat.side_effect = [
            request("inspect_tables"), request("execute_sql", sql="SELECT count(*) AS n FROM payments", purpose="笔数"),
            {"content": "猜测总金额为 999"}, {"content": '{"decision":"retry","feedback":"应给出总金额"}'},
            request("execute_sql", sql=TOTAL, purpose="订单支付额"), APPROVED,
        ]
        events = []
        agent = Agent(model, olist_registry(self.catalog), PROMPT)
        result = await agent.run("全部订单支付额多少分？", on_event=events.append)
        self.assertEqual(result.status, "completed")
        self.assertIn("[2]", result.answer)
        self.assertIn("支付分 340", result.answer)
        self.assertNotIn("999", result.answer)
        self.assertEqual(len(result.evidence), 2)
        self.assertEqual(result.evidence[-1]["data"]["tables"], ["order_totals", "orders"])
        self.assertEqual(result.evidence[-1]["dataset_version"], self.catalog.version)
        self.assertIn("verification.failed", [e.kind for e in events])

    async def test_single_total_rejects_extra_groups_before_audit(self):
        model = AsyncMock()
        model.chat.side_effect = [
            request("execute_sql", sql="SELECT order_id FROM orders", purpose="明细"),
            {"content": "完成"},
            request("execute_sql", sql="SELECT COUNT(*) AS 订单数 FROM orders", purpose="汇总"),
            {"content": "完成"}, APPROVED,
        ]
        result = await Agent(model, olist_registry(self.catalog), PROMPT).run("统计订单数，全期合计一行。")
        self.assertEqual(result.status, "completed", result.answer)
        self.assertEqual(result.calls, 2)
        self.assertIn("[2] 汇总", result.answer)
        self.assertNotIn("明细", result.answer)
        self.assertFalse(single_total("按月各一行，另加全期合计一行"))
        self.assertTrue(single_total("只返回 1 行"))

    async def test_explicit_column_order_requires_new_evidence(self):
        model = AsyncMock()
        buyers = "COUNT(DISTINCT customer_unique_id) AS 去重买家数"
        orders = "COUNT(order_id) AS 订单数"
        source = "FROM orders JOIN customers USING(customer_id)"
        model.chat.side_effect = [
            request("execute_sql", sql=f"SELECT {orders}, {buyers} {source}", purpose="首次汇总"),
            {"content": "完成"},
            request("execute_sql", sql=f"SELECT {buyers}, {orders} {source}", purpose="按指定顺序汇总"),
            {"content": "完成"}, APPROVED,
        ]
        result = await Agent(model, olist_registry(self.catalog), PROMPT).run("按顺序给出去重买家数与订单数，全期合计一行。")
        self.assertEqual((result.status, result.calls), ("completed", 2))
        self.assertEqual([e["data"]["rows"] for e in result.evidence], [[[2, 1]], [[1, 2]]])
        self.assertIn("[2] 按指定顺序汇总", result.answer)
        self.assertIn("去重买家数 1  ·  订单数 2", result.answer)

    def test_order_check_requires_an_explicit_matching_list(self):
        columns = ["订单数", "商品额", "客单价"]
        self.assertTrue(wrong_column_order("请依次列出商品额、订单数、客单价。", columns))
        for question in ("比较商品额、订单数与客单价", "按顺序给出订单数、商品额和客单价",
                         "按顺序返回商品额、订单量、客单价", "商品额和订单数按顺序排名"):
            self.assertFalse(wrong_column_order(question, columns))

    async def test_all_null_needs_input(self):
        model = AsyncMock()
        model.chat.side_effect = [request("execute_sql", sql="SELECT SUM(goods_cents) AS m FROM order_totals "
                                         "WHERE order_id='b'", purpose="商品额"), {"content": "已完成"}]
        agent = Agent(model, olist_registry(self.catalog), PROMPT)
        result = await agent.run("订单 b 的商品金额")
        self.assertEqual(result.status, "needs_input")
        self.assertEqual(model.chat.await_count, 2)
