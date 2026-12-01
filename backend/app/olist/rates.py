"""对比两个自然月的比率，先验证方向，再分解人群占比和组内比率的影响。"""

from dataclasses import dataclass
from fractions import Fraction
import re

from app.tools.registry import Review

from .periods import MONTH, periods_sql
from .steps import QueryPlan


@dataclass(frozen=True)
class Metric:
    name: str
    definition: str
    samples: str
    complete: str = "1"


BASKET = """CASE WHEN t.items=1 THEN '单件' WHEN t.items>1 THEN '多件' ELSE '件数未知' END"""


def cohort(condition: str) -> str:
    # 先在全部签收记录中找到每个买家的首单，再筛首购月份。并列首单按订单号选归属。
    return f"""WITH history AS (
        SELECT c.customer_unique_id AS buyer, o.order_id, c.customer_state, o.order_purchase_timestamp AS ts,
               FIRST_VALUE(o.order_purchase_timestamp) OVER w AS first_ts, ROW_NUMBER() OVER w AS seq
        FROM orders o JOIN customers c USING(customer_id) WHERE o.order_status='delivered'
        WINDOW w AS (PARTITION BY c.customer_unique_id ORDER BY o.order_purchase_timestamp,o.order_id)
    ), buyers AS (
        SELECT buyer, substr(first_ts,1,7) AS m,
               MAX(CASE WHEN seq=1 THEN customer_state END) AS region,
               MAX(CASE WHEN seq=1 THEN order_id END) AS first_order,
               MAX({condition}) AS hit
        FROM history WHERE substr(first_ts,1,7) IN (SELECT month FROM periods)
        GROUP BY buyer, substr(first_ts,1,7))
    SELECT m, COALESCE(region,'未知州') AS regions, {BASKET} AS basket, hit
    FROM buyers LEFT JOIN order_totals t ON t.order_id=first_order"""


CUTOFF = "(SELECT date(MAX(order_purchase_timestamp)) FROM orders WHERE order_status='delivered')"


def repurchase(days: int) -> Metric:
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("复购窗口须为 1 至 365 天")
    return Metric(
        f"{days} 天复购率", f"以首次已签收订单的下单月划分买家，首单后 {days} 天内再次下单且签收计为复购。"
        "同一时刻的订单不计复购。按首单的买家州和件数分组。",
        cohort(f"unixepoch(ts)>unixepoch(first_ts) AND unixepoch(ts)<=unixepoch(first_ts)+{days}*86400"),
        f"date(p.month||'-01','+1 month','+{days} days')<={CUTOFF}")


def metric_for(scope: dict) -> Metric:
    if scope["mode"] == "repurchase":
        return repurchase(scope.get("days") or 90)
    return METRICS[scope["mode"]]


METRICS = {
    "bad_review": Metric(
        "差评订单率", "按下单月统计有有效评分的已签收订单。每单取最低评分，1 至 2 星计为差评。",
        f"""SELECT substr(o.order_purchase_timestamp,1,7) AS m, COALESCE(c.customer_state,'未知州') AS regions,
            {BASKET} AS basket, r.score<=2 AS hit
            FROM orders o JOIN (
                SELECT order_id, MIN(review_score) AS score FROM reviews
                WHERE review_score BETWEEN 1 AND 5 GROUP BY order_id
            ) r USING(order_id)
            LEFT JOIN customers c USING(customer_id) LEFT JOIN order_totals t USING(order_id)
            WHERE substr(o.order_purchase_timestamp,1,7) IN (SELECT month FROM periods)
            AND o.order_status='delivered'"""),
    "retention": Metric(
        "次月留存率", "按首次已签收订单的下单月划分买家，紧接的自然月再下单且签收计为留存。"
        "按首单的买家州和件数分组。",
        cohort("substr(ts,1,7)=strftime('%Y-%m',first_ts,'start of month','+1 month')"),
        f"date(p.month||'-01','+2 months')<={CUTOFF}"),
    "repurchase": repurchase(90),
    "late": Metric(
        "物流延迟率", "按下单月统计已签收且实际与预计送达日期齐全的订单，实际送达日晚于预计日计为延迟。",
        f"""SELECT substr(o.order_purchase_timestamp,1,7) AS m, COALESCE(c.customer_state,'未知州') AS regions,
            {BASKET} AS basket, date(o.order_delivered_customer_date)>date(o.order_estimated_delivery_date) AS hit
            FROM orders o LEFT JOIN customers c USING(customer_id) LEFT JOIN order_totals t USING(order_id)
            WHERE substr(o.order_purchase_timestamp,1,7) IN (SELECT month FROM periods)
            AND o.order_status='delivered' AND date(o.order_delivered_customer_date) IS NOT NULL
            AND date(o.order_estimated_delivery_date) IS NOT NULL"""),
}
LABELS = {"regions": "按买家州分解比率变化", "basket": "按订单件数分解比率变化"}
AUDIT = """核对用户问题、scope、报告和本轮汇总证据。只返回 JSON。历史只帮助理解追问。
核对指标、范围、比较方向和基准，省略年份取最近有签收订单的同月，追问继承 scope 的年月和间隔。
先比较两期命中数与样本数之比。用户假设与事实不符时，应认可报告纠正前提后停止调查。
每个维度分别对账，分组结果依次是基期样本数、命中数、目标期样本数、命中数。报告展示贡献最大的部分组。
报告中的百分点使用未舍入的原始比率计算。不同维度相互重叠，不能相加或声称业务因果。
通过返回 {"decision":"approve","feedback":""}，口径不符时返回 {"decision":"clarify","feedback":"需要确认的问题"}。
本次口径如下。
"""


def query(scope: dict, axis: str | None = None) -> str:
    metric = metric_for(scope)
    source = f"{periods_sql(scope)}, samples AS ({metric.samples})"
    if axis is None:
        return f"""{source}
        SELECT p.month, COUNT(s.hit) AS n, SUM(s.hit) AS hits, {metric.complete} AS complete
        FROM periods p LEFT JOIN samples s ON s.m=p.month GROUP BY p.seq,p.month ORDER BY p.seq"""
    if axis not in LABELS:
        raise ValueError("不支持的分组维度")
    return f"""{source}
    SELECT s.{axis} AS label, SUM(p.seq=0) AS n0, SUM((p.seq=0)*s.hit) AS hits0,
           SUM(p.seq=1) AS n1, SUM((p.seq=1)*s.hit) AS hits1
    FROM periods p JOIN samples s ON s.m=p.month GROUP BY s.{axis} ORDER BY label"""


def problem(rows: list) -> str:
    if len(rows) != 2 or any(not m or len(m) != 7 or not re.fullmatch(MONTH, m) or not n
                             or hits is None or not 0 <= hits <= n for m, n, hits, _ in rows):
        return "至少一期缺少有效样本，无法计算比率。请指定有数据的两个月。"
    if rows[0][0] >= rows[1][0]:
        return "请指定早于调查月的基准月。"
    if not all(r[3] for r in rows):
        return "数据未覆盖完整观察期，请选择更早的首购月，避免把尚未观察到的回访算作流失。"
    return ""


def rate(row: list) -> Fraction:
    return Fraction(row[2], row[1])


def matches(scope: dict, rows: list) -> bool:
    change = rate(rows[1]) - rate(rows[0])
    return change > 0 if scope["direction"] == "up" else change < 0


def components(rows: list, groups: list) -> list[tuple[str, Fraction, Fraction]]:
    """先按基期组内率替换样本占比，再替换组内率。仅出现一期的组只计构成变化。"""
    if (len({g[0] for g in groups}) != len(groups) or
            any(not (0 <= a <= n and 0 <= b <= k and n + k) for _, n, a, k, b in groups) or
            [sum(g[i] for g in groups) for i in range(1, 5)] != [*rows[0][1:3], *rows[1][1:3]]):
        return []
    parts = []
    for label, n, a, k, b in groups:
        w0, w1 = Fraction(n, rows[0][1]), Fraction(k, rows[1][1])
        before = Fraction(a, n) if n else Fraction(b, k)
        after = Fraction(b, k) if k else before
        parts.append((label, (w1 - w0) * before, w1 * (after - before)))
    return parts


def schedule(scope: dict, evidence: list[dict], gaps: set[str]) -> list[dict]:
    metric = metric_for(scope)
    plan = QueryPlan({**LABELS, "summary": f"核对{metric.name}和样本量"}, evidence)
    rows = plan.add("summary", query(scope), "summary", [])
    if rows and not problem(rows) and matches(scope, rows):
        for axis in scope["focus"] or ["regions"]:
            groups = plan.add(axis, query(scope, axis), "rate_confirmed", ["summary"])
            if not groups or scope["focus"]:
                continue
            parts = components(rows, groups)
            # 同一地区内的变化与地区构成变化方向相反，换另一种分组检查。
            if sum(p[1] for p in parts) * sum(p[2] for p in parts) < 0:
                plan.add("basket", query(scope, "basket"), "rate_offset", [axis])
    return plan.finish()


def points(value: Fraction) -> str:
    return f"{100 * value:+.3f} 个百分点"


def verify(scope: dict, evidence: list[dict]) -> Review:
    steps = schedule(scope, evidence, set())[:-1]
    if any(len(s["evidence_ids"]) != 1 for s in steps):
        return Review("missing_rate_evidence", clarification="缺少唯一的比率计算依据，请重新发起调查。")
    ids = [s["evidence_ids"][0] for s in steps]
    facts = tuple(evidence[i-1]["data"] for i in ids)
    rows = facts[0]["rows"]
    error = problem(rows)
    if error:
        return Review("incomplete_period", clarification=error)
    metric = metric_for(scope)
    old, new = rows
    change = rate(new) - rate(old)
    lines = [f"{new[0]} 比 {old[0]}，{metric.name}变化 {points(change)}。[{ids[0]}]",
             f"{old[2]:,}/{old[1]:,}（{rate(old):.3%}）→ {new[2]:,}/{new[1]:,}（{rate(new):.3%}）。",
             metric.definition]
    if not matches(scope, rows):
        expected = "上升" if scope["direction"] == "up" else "下降"
        lines.append(f"未出现预期的{expected}，停止追查。")
    for step, index, fact in zip(steps[1:], ids[1:], facts[1:], strict=True):
        parts = components(rows, fact["rows"])
        if not parts or sum(a+b for _, a, b in parts) != change:
            return Review("rate_mismatch", clarification="分组样本量、命中数或贡献与全站不一致，请检查关联。")
        mix = sum(a for _, a, _ in parts)
        lines.extend(["", f"{step['label']} [{index}]",
                      f"样本构成变化贡献 {points(mix)}，组内比率变化贡献 {points(change - mix)}。"])
        ranked = sorted(parts, key=lambda p: (p[1]+p[2]), reverse=change > 0)
        for label, composition, within in ranked[:3]:
            if (composition + within) * change > 0:
                lines.append(f"{label} 合计贡献 {points(composition + within)}。")
    if len(facts) > 1:
        lines.append("先改变各组样本占比，再改变组内比率。仅出现一期的组计入构成变化。每个维度最多列出三组，"
                     "不同维度不能相加。贡献只描述差异，无法证明业务因果。")
    return Review("rate_investigation", "\n".join(lines), facts=facts, sources=tuple((i,) for i in ids))
