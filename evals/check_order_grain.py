"""用真实快照验证订单数相同、金额不同的两条 SQL 能被区分。"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.olist.agent import execute_sql, verify_results
from app.olist.catalog import load_catalog


JULY = """WITH july AS (
    SELECT order_id FROM orders WHERE order_status='delivered'
    AND order_purchase_timestamp >= '2018-07-01' AND order_purchase_timestamp < '2018-08-01'
)"""
QUERIES = {
    "直接关联": """SELECT COUNT(DISTINCT order_id) AS n, SUM(price_cents) AS goods, SUM(payment_value_cents) AS paid
                   FROM july JOIN order_items USING(order_id) JOIN payments USING(order_id)""",
    "整单汇总": """SELECT COUNT(*) AS n, SUM(goods_cents) AS goods, SUM(paid_cents) AS paid
                   FROM july JOIN order_totals USING(order_id)""",
    "各自汇总": """, items AS (SELECT order_id,SUM(price_cents) AS goods FROM order_items GROUP BY order_id),
                      pay AS (SELECT order_id,SUM(payment_value_cents) AS paid FROM payments GROUP BY order_id)
                    SELECT COUNT(*) AS n, SUM(goods) AS goods, SUM(paid) AS paid
                    FROM july JOIN items USING(order_id) JOIN pay USING(order_id)""",
}


def run() -> int:
    catalog = load_catalog()
    # 两项金额分开核算，参考值不依赖整单汇总，也不依赖两张明细之间的关联。
    expected = execute_sql(catalog, JULY + """
        SELECT (SELECT COUNT(*) FROM july) AS n,
               (SELECT SUM(price_cents) FROM order_items WHERE order_id IN (SELECT order_id FROM july)) AS goods,
               (SELECT SUM(payment_value_cents) FROM payments WHERE order_id IN (SELECT order_id FROM july)) AS paid
    """)["rows"]
    if expected != [[6159, 86795346, 102790386]]:
        raise ValueError("请确认 Olist 快照版本，独立参考值与公开数据不一致。")
    passed = 0
    for label, sql in QUERIES.items():
        fact = execute_sql(catalog, JULY + sql)
        review = verify_results({"mode": "sql", "question": "按订单统计七月商品额和支付额"},
                                [{"data": fact, "summary": label}])
        if label == "直接关联":
            ok = (fact["rows"] == [[6159, 89748491, 130722818]] and review.code == "repeated_amount"
                  and not review.answer and bool(review.feedback))
        else:
            ok = fact["rows"] == expected and review.code == "sql_result" and review.sources == ((1,),)
        print(label, "通过" if ok else "失败", fact["rows"], review.code)
        passed += ok
    return int(passed != len(QUERIES))


if __name__ == "__main__":
    sys.exit(run())
