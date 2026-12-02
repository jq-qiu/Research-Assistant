"""Olist 语义层。统一统计粒度、指标定义、数据来源、允许的分组与候选因素。"""

from dataclasses import dataclass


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
    return RATIOS[scope["mode"]]


RATIOS = {
    "bad_review": Metric(
        "差评订单率", "按下单月统计有有效评分的已签收订单。每单取最低评分，1 至 2 星计为差评。",
        f"""SELECT substr(o.order_purchase_timestamp,1,7) AS m, COALESCE(c.customer_state,'未知州') AS regions,
            CAST(strftime('%d',o.order_purchase_timestamp) AS INTEGER) AS d,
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
            CAST(strftime('%d',o.order_purchase_timestamp) AS INTEGER) AS d,
            {BASKET} AS basket, date(o.order_delivered_customer_date)>date(o.order_estimated_delivery_date) AS hit
            FROM orders o LEFT JOIN customers c USING(customer_id) LEFT JOIN order_totals t USING(order_id)
            WHERE substr(o.order_purchase_timestamp,1,7) IN (SELECT month FROM periods)
            AND o.order_status='delivered' AND date(o.order_delivered_customer_date) IS NOT NULL
            AND date(o.order_estimated_delivery_date) IS NOT NULL"""),
}

@dataclass(frozen=True)
class Dimension:
    name: str
    aliases: tuple[str, ...]
    effects: tuple[str, str] | None = None


DIMENSIONS = {
    "regions": Dimension("买家州", ("买家所在州", "州", "地区", "区域"), ("买家州构成", "州内比率")),
    "basket": Dimension("订单件数", ("件数", "单多件"), ("订单件数构成", "同件数组内比率")),
    "buyers": Dimension("新老买家", ("新老客",)),
    "categories": Dimension("商品品类", ("品类",)),
}
AXES = {alias: key for key, dim in DIMENSIONS.items() for alias in (dim.name, *dim.aliases)}
RATIO_AXES = tuple(key for key, dim in DIMENSIONS.items() if dim.effects)
FACTORS = {"volume": "订单量", "order_value": "客单价"}
for key in RATIO_AXES:
    mix, within = DIMENSIONS[key].effects
    FACTORS.update({f"{key}_mix": mix, f"{key}_within": within})


@dataclass(frozen=True)
class Measure:
    name: str
    grain: str
    source: str
    dimensions: tuple[str, ...]
    description: str
    ratio: bool = True
    window: bool = False

    @property
    def factors(self) -> tuple[str, ...]:
        if not self.ratio:
            return ("volume", "order_value")
        return tuple(f"{axis}_{suffix}" for axis in self.dimensions for suffix in ("mix", "within"))


MEASURES = {
    "decline": Measure("商品销售额", "已签收订单", "K01", ("categories", "regions", "buyers"),
                       "按下单月，不含运费。仅调查全站商品额下降。", ratio=False),
    "late": Measure("物流延迟率", "已签收订单", "K02", RATIO_AXES, RATIOS["late"].definition),
    "bad_review": Measure("差评订单率", "有效评分订单", "K05", RATIO_AXES, RATIOS["bad_review"].definition),
    "retention": Measure("次月留存率", "首购买家", "K04", RATIO_AXES, RATIOS["retention"].definition),
    "repurchase": Measure("复购率", "首购买家", "K03", RATIO_AXES,
                          "首笔已签收订单后 N 天内再次下单且签收。days 须填写用户指定的 1 至 365 整数天。", window=True),
}


def glossary() -> str:
    metrics = [f"{code} {m.name}（按{m.grain}）{m.description}" for code, m in MEASURES.items()]
    axes = "、".join(f"{a} {d.name}" for a, d in DIMENSIONS.items())
    tests = "、".join(f"{code} {name}" for code, name in FACTORS.items())
    return "\n".join([*metrics, "可选维度 " + axes, "可验证的因素 " + tests])
