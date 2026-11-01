"""用全站签收商品额验证降幅，再按已有证据选择下钻维度。"""

import re
from fractions import Fraction

from . import coverage
from .catalog import GOODS
from .periods import MONTH
from .steps import QueryPlan


EXAMPLE = "帮我调查一下为什么 8 月销售额下降了。"
LABELS = {"summary": "核对订单量和客单价", "categories": "定位商品品类", "detail": "验证重点品类的销量和件均金额",
          "buyers": "比较新老买家", "regions": "比较买家所在州"}
FOCUS_SHARE = Fraction(1, 2)


def overview(scope: dict) -> str:
    return coverage.summary_sql(scope, f"""
        SELECT substr(o.order_purchase_timestamp,1,7) AS m,
               CAST(strftime('%d',o.order_purchase_timestamp) AS INTEGER) AS d,
               t.{GOODS.total} AS cents, t.items AS units
        FROM orders o LEFT JOIN order_totals t USING(order_id)
        WHERE o.order_status='delivered' AND substr(o.order_purchase_timestamp,1,7) IN (SELECT month FROM periods)""")


def breakdown(axis: str, old: str, new: str) -> str:
    # 各分解维度独立覆盖全站，按两期并集分组，允许只在某一期有销售的组。
    source = "orders o JOIN order_totals t USING(order_id) JOIN customers c USING(customer_id)"
    amount = f"t.{GOODS.total}"
    prefix = ""
    if axis == "categories":
        source = "orders o JOIN order_items i USING(order_id) LEFT JOIN products p USING(product_id)"
        label, amount = "COALESCE(p.product_category_name,'未知品类')", f"i.{GOODS.detail}"
    elif axis == "buyers":
        prefix = """first_buy AS (SELECT c.customer_unique_id, MIN(substr(o.order_purchase_timestamp,1,7)) AS first_month
                    FROM orders o JOIN customers c USING(customer_id) WHERE o.order_status='delivered'
                    GROUP BY c.customer_unique_id),"""
        source += " JOIN first_buy f USING(customer_unique_id)"
        label = "CASE WHEN f.first_month=substr(o.order_purchase_timestamp,1,7) THEN '新买家' ELSE '老买家' END"
    else:
        label = "COALESCE(c.customer_state,'未知州')"
    return f"""WITH {prefix}
    details AS (SELECT {label} AS label, substr(o.order_purchase_timestamp,1,7) AS month,
                       {amount} AS cents, o.order_id
                FROM {source} WHERE o.order_status='delivered'
                AND substr(o.order_purchase_timestamp,1,7) IN ('{old}','{new}')),
    totals AS (SELECT label,
        SUM(CASE WHEN month='{old}' THEN cents ELSE 0 END) AS before_cents,
        SUM(CASE WHEN month='{new}' THEN cents ELSE 0 END) AS after_cents,
        COUNT(DISTINCT CASE WHEN month='{old}' THEN order_id END) AS before_orders,
        COUNT(DISTINCT CASE WHEN month='{new}' THEN order_id END) AS after_orders
        FROM details GROUP BY label)
    SELECT label,before_cents,after_cents,before_orders,after_orders,
           SUM(before_cents) OVER () AS all_before,SUM(after_cents) OVER () AS all_after
    FROM totals ORDER BY after_cents-before_cents,label LIMIT 3"""


def problem(rows: list) -> str:
    if len(rows) != 2 or any(len(r) != 12 or not r[0] or len(r[0]) != 7 or not re.fullmatch(MONTH, r[0]) for r in rows):
        return "两期中至少一个月没有已签收订单，无法比较。请指定有数据的两个月。"
    if error := coverage.empty_month(rows, "已签收订单"):
        return error
    if rows[0][0] >= rows[1][0]:
        return "请提供早于调查月份的基准月。"
    if any(r[1] != r[2] or r[3] is None or not r[4] for r in rows):
        return "已签收订单缺少商品明细，无法确认完整销售额，请先补齐数据。"
    return ""


def effects(rows: list) -> tuple[int, int]:
    (_, n0, _, s0), (_, n1, _, s1) = (r[:4] for r in rows)
    # 先固定基期客单价改变订单数，余量归于客单价变化。只在分解完成时舍入到分。
    volume = round(Fraction(s0 * (n1 - n0), n0))
    return volume, s1 - s0 - volume


def category_detail(name: str, old: str, new: str) -> str:
    # 标签来自已核对的分组结果，按文本字面量转义。某期没有销售时件数和金额均计零。
    literal = name.replace("'", "''")
    return f"""WITH lines AS (
        SELECT substr(order_purchase_timestamp,1,7) AS month, {GOODS.detail} AS price_cents
        FROM orders JOIN order_items USING(order_id) LEFT JOIN products USING(product_id)
        WHERE order_status='delivered' AND substr(order_purchase_timestamp,1,7) IN ('{old}','{new}')
        AND COALESCE(product_category_name,'未知品类')='{literal}')
    SELECT '{literal}' AS category,
        SUM(month='{old}') AS old_units, SUM(month='{new}') AS new_units,
        SUM(CASE WHEN month='{old}' THEN price_cents ELSE 0 END) AS old_cents,
        SUM(CASE WHEN month='{new}' THEN price_cents ELSE 0 END) AS new_cents
    FROM lines"""


def schedule(scope: dict, evidence: list[dict], gaps: set[str]) -> list[dict]:
    if scope["mode"] != "decline":
        return []
    plan = QueryPlan(LABELS, evidence)
    rows = plan.add("summary", overview(scope), "summary", [])
    if rows and not problem(rows) and rows[1][3] < rows[0][3] and not coverage.assess("decline", rows).blocked:
        volume, price = effects(rows)
        axes = []
        if price < 0:
            axes.append("categories")
        if volume < 0:
            axes.extend(["buyers", "regions"])
        axes = list(dict.fromkeys(axes + scope["focus"]))
        primary = {}
        reason = "both_drop" if max(volume, price) < 0 else "price_drop" if price < 0 else "volume_drop"
        for axis in axes:
            primary[axis] = plan.add(axis, breakdown(axis, rows[0][0], rows[1][0]), reason, ["summary"])
        # 两个因素互相抵消时，先核对主要方向，再从其他维度交叉检查。
        if all(primary.values()) and max(volume, price) > 0:
            for axis in ("categories", "buyers", "regions"):
                if axis not in axes:
                    primary[axis] = plan.add(axis, breakdown(axis, rows[0][0], rows[1][0]), "offset", axes)
        if primary.get("categories"):
            name, start, end, *_ = primary["categories"][0]
            if start - end >= FOCUS_SHARE * (rows[0][3] - rows[1][3]):
                plan.add("detail", category_detail(name, rows[0][0], rows[1][0]), "concentration", ["categories"])
    return plan.finish()
