"""Olist 各题的独立参考查询。只读原表，不依赖供 Agent 使用的订单汇总表。"""

SQL = {
    "sales": """
        WITH amounts AS (SELECT order_id, SUM(price_cents) AS cents FROM order_items GROUP BY order_id)
        SELECT substr(order_purchase_timestamp,1,7) AS month, COUNT(*) AS n,
               SUM(cents)/100.0 AS goods, ROUND(AVG(cents)/100,2) AS avg_value
        FROM orders JOIN amounts USING(order_id)
        WHERE order_status='delivered' AND order_purchase_timestamp >= '2018-07-01'
          AND order_purchase_timestamp < '2018-09-01'
        GROUP BY month ORDER BY month""",
    "drivers": """
        WITH category AS (
          SELECT COALESCE(product_category_name,'unknown') AS name,
                 SUM(CASE WHEN order_purchase_timestamp < '2018-08-01' THEN price_cents ELSE 0 END) AS july,
                 SUM(CASE WHEN order_purchase_timestamp >= '2018-08-01' THEN price_cents ELSE 0 END) AS aug
          FROM orders JOIN order_items USING(order_id) JOIN products USING(product_id)
          WHERE order_status='delivered' AND order_purchase_timestamp >= '2018-07-01'
            AND order_purchase_timestamp < '2018-09-01'
          GROUP BY 1
        ) SELECT name, july/100.0 AS july_brl, aug/100.0 AS aug_brl, (aug-july)/100.0 AS delta
          FROM category WHERE aug<july ORDER BY delta,name LIMIT 3""",
    "returns": """
        WITH history AS (
          SELECT order_id, customer_unique_id AS buyer, substr(order_purchase_timestamp,1,7) AS month,
                 MIN(substr(order_purchase_timestamp,1,7)) OVER (PARTITION BY customer_unique_id) AS first_month
          FROM orders JOIN customers USING(customer_id) WHERE order_status='delivered'
        )
        SELECT CASE WHEN first_month=month THEN '新买家' ELSE '老买家' END AS cohort,
               COUNT(DISTINCT buyer) AS buyers, COUNT(DISTINCT order_id) AS n, SUM(price_cents)/100.0 AS goods
        FROM history JOIN order_items USING(order_id) WHERE month='2018-08' GROUP BY 1 ORDER BY 1""",
    "repurchase": """
        WITH history AS (
          SELECT customer_unique_id AS buyer, unixepoch(order_purchase_timestamp) AS ts,
                 unixepoch(MIN(order_purchase_timestamp) OVER (PARTITION BY customer_unique_id)) AS first
          FROM orders JOIN customers USING(customer_id) WHERE order_status='delivered'
        ), buyers AS (
          SELECT buyer, MAX(ts>first AND ts<=first+90*86400) AS repeated FROM history
          WHERE first>=unixepoch('2018-01-01') AND first<unixepoch('2018-04-01') GROUP BY buyer
        )
        SELECT COUNT(*) AS buyers, SUM(repeated) AS repeated,
               ROUND(100.0*AVG(repeated),2) AS pct FROM buyers""",
    "delay": """
        WITH ratings AS (SELECT order_id, MIN(review_score) AS score FROM reviews GROUP BY order_id)
        SELECT CASE WHEN date(order_delivered_customer_date)>date(order_estimated_delivery_date)
                    THEN '迟到' ELSE '未迟到' END AS segment, COUNT(*) AS n,
               SUM(score<=2) AS bad, ROUND(100.0*AVG(score<=2),2) AS pct
        FROM orders JOIN ratings USING(order_id)
        WHERE order_status='delivered' AND order_delivered_customer_date IS NOT NULL
          AND order_estimated_delivery_date IS NOT NULL GROUP BY 1 ORDER BY 1""",
    "regions": """
        WITH delivery AS (
          SELECT customer_state, date(order_delivered_customer_date)>date(order_estimated_delivery_date) AS late
          FROM orders JOIN customers USING(customer_id)
          WHERE order_status='delivered' AND order_delivered_customer_date IS NOT NULL
            AND order_estimated_delivery_date IS NOT NULL
        )
        SELECT customer_state, COUNT(*) AS n, SUM(late) AS late_count, ROUND(100*AVG(late),2) AS pct
        FROM delivery GROUP BY customer_state HAVING COUNT(*)>=1000
        ORDER BY AVG(late) DESC, customer_state LIMIT 3""",
    "shipping": """
        SELECT CASE WHEN seller_state=customer_state THEN '同州' ELSE '跨州' END AS segment,
               COUNT(*) AS n, SUM(freight_value_cents)/100.0 AS freight, SUM(price_cents)/100.0 AS goods,
               ROUND(100.0*SUM(freight_value_cents)/SUM(price_cents),2) AS pct
        FROM orders JOIN customers USING(customer_id) JOIN order_items USING(order_id) JOIN sellers USING(seller_id)
        WHERE order_status='delivered' GROUP BY 1 ORDER BY 1""",
    "fanout": """
        WITH i AS (SELECT order_id, COUNT(*) AS n FROM order_items GROUP BY order_id HAVING COUNT(*)>1),
             p AS (SELECT order_id, SUM(payment_value_cents) AS paid FROM payments GROUP BY order_id HAVING COUNT(*)>1)
        SELECT COUNT(*) AS orders, SUM(paid)/100.0 AS actual, SUM(paid*n)/100.0 AS inflated
        FROM i JOIN p USING(order_id)""",
    "balance": """
        WITH lines AS (
          SELECT order_id, price_cents+freight_value_cents AS delta, 1 AS item FROM order_items
          UNION ALL SELECT order_id, -payment_value_cents, 0 FROM payments
        ), totals AS (
          SELECT order_id, ABS(SUM(delta)) AS diff FROM lines
          GROUP BY order_id HAVING MIN(item)=0 AND MAX(item)=1
        )
        SELECT COUNT(*) AS n, SUM(diff<>0) AS mismatches, SUM(diff)/100.0 AS abs_diff
        FROM totals JOIN orders USING(order_id) WHERE order_status='delivered'""",
    "installments": """
        WITH single_payment AS (
          SELECT order_id, MAX(payment_value_cents) AS amount, MAX(payment_installments) AS periods
          FROM payments GROUP BY order_id HAVING COUNT(*)=1 AND MAX(payment_type)='credit_card'
        ), items AS (SELECT order_id, COUNT(*) AS qty FROM order_items GROUP BY order_id)
        SELECT CASE WHEN periods=1 THEN '一次付清' ELSE '多期' END AS segment,
               COUNT(*) AS n, ROUND(AVG(amount)/100,2) AS avg_paid, ROUND(100*AVG(qty>1),2) AS multi_pct
        FROM single_payment JOIN orders USING(order_id) JOIN items USING(order_id)
        WHERE order_status='delivered' AND periods>=1 GROUP BY 1 ORDER BY 1""",
}
