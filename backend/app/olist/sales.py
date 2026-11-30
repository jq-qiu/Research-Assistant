"""用全站签收商品额验证降幅，再按已有证据选择下钻维度。"""

import json
import re
from fractions import Fraction
from typing import Literal

from pydantic import Field, ValidationError

from app.planner.periods import month_mentions
from app.tools.base import Arguments, NeedsInput
from app.tools.registry import AskModel, InvalidPlan, Review


EXAMPLE = "帮我调查一下为什么 8 月销售额下降了。"
LABELS = {"summary": "核对订单量和客单价", "categories": "定位商品品类", "detail": "验证重点品类的销量和件均金额",
          "buyers": "比较新老买家", "regions": "比较买家所在州"}
FOCUS_SHARE = Fraction(1, 2)
MONTH = r"^(?:[1-9][0-9]{3}-)?(?:0[1-9]|1[0-2])$"


class Goal(Arguments):
    mode: Literal["decline", "sql", "clarify"]
    target: str | None = Field(default=None, pattern=MONTH)
    baseline: str | None = Field(default=None, pattern=MONTH)
    focus: list[Literal["categories", "buyers", "regions"]] = Field(default_factory=list, max_length=3)


PLAN = """从用户的 Olist 问题提取调查目标。只返回 JSON，不生成 SQL。历史只用于解释追问。
全站按下单月统计已签收订单商品额（不含运费）下降的原因，用 decline。
两个时期必须为月份。target 为调查月份，baseline 为基准月份，未明确基准时填 null 表示上个月。
月份按 YYYY-MM 或 MM 输出。用户只写八月时 target="08"，程序自动查找最近有数据的同月，绝不因年份省略而澄清。
未给出比较基准时系统按上月比较，不需要向用户确认。明确同比且指定年份时基准为去年同月。
focus 列出用户明确要求检查的维度，品类 categories、新老买家 buyers、买家州 regions，否则为空数组。
例如 {"mode":"decline","target":"08","baseline":null,"focus":[]}。
缺目标月、比较方向不清、未指定年份的同比或要求凭交易记录证明业务因果时返回 {"mode":"clarify"}。
普通统计、不同指标、含运费、限定区域或品类、周或季度、增长分析、要求仅看某维度等不同口径，
必须返回 {"mode":"sql"} 交给常规分析。不要忽略用户筛选范围。"""


def candidate(question: str) -> bool:
    return bool(re.search(r"销售额|商品额|成交额|营收|GMV", question, re.I)
                and re.search(r"为何|为什么|怎么回事|怎么会|原因|调查|诊断|归因|找出|分析.*[跌降]|[跌降].*分析", question))


async def plan(question: str, history: list[dict], previous: dict, ask: AskModel) -> dict:
    ordinary = {"mode": "sql", "question": question}
    if not (candidate(question) or previous.get("mode") == "decline" or
            (len(history) >= 2 and candidate(history[-2]["content"]) and
             re.search(r"月|^\d{4}-\d{2}", question))):
        return ordinary
    mentions = month_mentions(question)
    payload = {"question": question, "history": history, "previous": previous, "explicit_months": mentions}
    content = await ask([{"role": "system", "content": PLAN},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}])
    try:
        goal = Goal.model_validate_json(content)
    except ValidationError:
        raise InvalidPlan from None
    if goal.mode == "sql":
        return ordinary
    if len(mentions) == 1 and not re.search("同比|去年|前年|今年|上年|往年|同期", question):
        # 正常调查的用户输入已指明单月。不能让模型静默改成另一年月，或擅自引入其他比较期。
        if goal.mode == "decline" and not history:
            goal.target, goal.baseline = mentions[0], None
    if len(mentions) >= 2 and goal.mode == "decline":
        if not goal.target or not goal.baseline or not all(
            any(value.endswith(m) for value in (goal.target, goal.baseline)) for m in mentions
        ):
            raise NeedsInput("模型识别的比较月份与问题不一致，请明确调查月与基准月。")
    if goal.mode == "clarify" or not goal.target or goal.baseline == goal.target:
        raise NeedsInput("请明确调查的月份和比较基准，例如 2018 年 8 月比 7 月。订单数据只能分析变化贡献。")
    return goal.model_dump()


def overview(scope: dict) -> str:
    # 月份只接受通过格式校验的年月或月序号。缺少年份时取数据中有签收记录的最近同月。
    target, base = scope["target"], scope["baseline"]
    new = f"'{target}'"
    if len(target) == 2:
        new = f"""(SELECT MAX(substr(order_purchase_timestamp,1,7)) FROM orders
                   WHERE order_status='delivered' AND substr(order_purchase_timestamp,6,2)='{target}')"""
    if not base:
        old = "strftime('%Y-%m', m||'-01','-1 month')"
    elif len(base) == 2:
        old = f"(CAST(substr(m,1,4) AS INTEGER)-('{base}'>=substr(m,6,2)))||'-{base}'"
    else:
        old = f"'{base}'"
    return f"""WITH target AS (SELECT {new} AS m),
    periods AS (SELECT 0 AS seq, {old} AS month FROM target UNION ALL SELECT 1, m FROM target)
    SELECT p.month, COUNT(o.order_id) AS orders, COUNT(t.goods_cents) AS priced,
           SUM(t.goods_cents) AS cents, SUM(t.items) AS units
    FROM periods p LEFT JOIN orders o ON o.order_status='delivered'
      AND substr(o.order_purchase_timestamp,1,7)=p.month
    LEFT JOIN order_totals t ON t.order_id=o.order_id GROUP BY p.seq,p.month ORDER BY p.seq"""


def breakdown(axis: str, old: str, new: str) -> str:
    # 各分解维度独立覆盖全站，按两期并集分组，允许只在某一期有销售的组。
    source = "orders o JOIN order_totals t USING(order_id) JOIN customers c USING(customer_id)"
    amount = "t.goods_cents"
    prefix = ""
    if axis == "categories":
        source = "orders o JOIN order_items i USING(order_id) LEFT JOIN products p USING(product_id)"
        label, amount = "COALESCE(p.product_category_name,'未知品类')", "i.price_cents"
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
    if len(rows) != 2 or any(not r[0] or len(r[0]) != 7 or not re.fullmatch(MONTH, r[0]) or not r[1] for r in rows):
        return "两期中至少一个月没有已签收订单，无法比较。请指定有数据的两个月。"
    if rows[0][0] >= rows[1][0]:
        return "请提供早于调查月份的基准月。"
    if any(r[1] != r[2] or r[3] is None or not r[4] for r in rows):
        return "已签收订单缺少商品明细，无法确认完整销售额，请先补齐数据。"
    return ""


def effects(rows: list) -> tuple[int, int]:
    (_, n0, _, s0, _), (_, n1, _, s1, _) = rows
    # 先固定基期客单价改变订单数，余量归于客单价变化。只在分解完成时舍入到分。
    volume = round(Fraction(s0 * (n1 - n0), n0))
    return volume, s1 - s0 - volume


def category_detail(name: str, old: str, new: str) -> str:
    # 标签来自已核对的分组结果，按文本字面量转义。某期没有销售时件数和金额均计零。
    literal = name.replace("'", "''")
    return f"""WITH lines AS (
        SELECT substr(order_purchase_timestamp,1,7) AS month, price_cents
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
    steps = []
    def add(key: str, sql: str, reason: str, depends: list[str]):
        ids = [i for i, e in enumerate(evidence, 1) if e["data"]["sql"] == sql]
        steps.append({"id": key, "label": LABELS[key], "tool": "execute_sql",
                      "arguments": {"purpose": LABELS[key], "sql": sql}, "reason": reason,
                      "depends_on": depends, "status": "completed" if ids else "ready", "evidence_ids": ids})
        return evidence[ids[0]-1]["data"]["rows"] if ids else None

    rows = add("summary", overview(scope), "summary", [])
    if rows and not problem(rows) and rows[1][3] < rows[0][3]:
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
            primary[axis] = add(axis, breakdown(axis, rows[0][0], rows[1][0]), reason, ["summary"])
        # 两个因素互相抵消时，先核对主要方向，再从其他维度交叉检查。
        if all(primary.values()) and max(volume, price) > 0:
            for axis in ("categories", "buyers", "regions"):
                if axis not in axes:
                    primary[axis] = add(axis, breakdown(axis, rows[0][0], rows[1][0]), "offset", axes)
        if primary.get("categories"):
            name, start, end, *_ = primary["categories"][0]
            if start - end >= FOCUS_SHARE * (rows[0][3] - rows[1][3]):
                add("detail", category_detail(name, rows[0][0], rows[1][0]), "concentration", ["categories"])
    steps.append({"id": "report", "label": "核对各维度合计并交付", "tool": None,
                  "depends_on": [s["id"] for s in steps], "evidence_ids": [],
                  "status": "ready" if all(s["status"] == "completed" for s in steps) else "blocked"})
    return steps
