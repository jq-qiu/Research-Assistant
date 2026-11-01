"""独立定义每个月应纳入的对象，核对分母时不复用模型的关联与筛选。"""

from dataclasses import dataclass

from app.tools.base import ToolError


@dataclass(frozen=True)
class Population:
    definition: str
    source: str
    month: str
    entity: str
    condition: str = "1"


def orders(definition: str, condition: str = "1") -> Population:
    return Population(definition, "orders o", "substr(o.order_purchase_timestamp,1,7)", "o.order_id", condition)


DELIVERED = "o.order_status='delivered'"
ORDER_POPULATIONS = {
    "all": orders("按下单月的全部订单"),
    "delivered": orders("按下单月的已签收订单", DELIVERED),
    "delivered_items": orders("按下单月已签收且有明细的订单",
                              DELIVERED + " AND o.order_id IN (SELECT order_id FROM order_totals WHERE items>0)"),
    "delivered_dates": orders("按下单月已签收且预计和实际送达日期有效的订单",
                              DELIVERED + " AND date(o.order_delivered_customer_date) IS NOT NULL "
                                          "AND date(o.order_estimated_delivery_date) IS NOT NULL"),
    "delivered_scores": orders("按下单月已签收且有有效评分的订单",
                               DELIVERED + " AND o.order_id IN (SELECT order_id FROM reviews "
                                           "WHERE review_score BETWEEN 1 AND 5)"),
}


def monthly_population(db, tables) -> dict[str, Population]:
    """导入合成快照时从可信元数据识别唯一月度主表，不把题目、业务表名或参考计数写进规则。"""
    tables = list(tables)
    has_declarations = "populations" in dict(db.execute(
        "SELECT name, 1 FROM sqlite_master WHERE type='table'").fetchall())
    candidates = []
    for table in tables:
        columns = db.execute("SELECT name, pk FROM pragma_table_info(?)", (table,)).fetchall()
        keys = [name for name, pk in columns if pk]
        months = [name for name, _ in columns if name.lower() == "month" or name.lower().endswith("_month")]
        if len(keys) == len(months) == 1 and keys != months:
            candidates.append((table, months[0], keys[0]))
    if len(candidates) != 1:
        return {}
    table, month, key = candidates[0]

    def quoted(name):
        return '"' + name.replace('"', '""') + '"'

    base = Population(f"{table} 全表按 {month} 统计，每个 {key} 一次",
                      quoted(table), quoted(month), quoted(key))
    result = {"all": base}
    # 数据提供者可在库里用 populations 表登记自定义分母（如「已关闭工单」），
    # 不再需要为每个新业务在 Python 里手写 Population。
    result.update(_declared_populations(db, base, has_declarations))
    return result


def _declared_populations(db, base: Population, has_declarations: bool) -> dict[str, Population]:
    """读取 populations(name, definition, condition) 声明表并验证条件可执行。"""
    if not has_declarations:
        return {}
    try:
        rows = db.execute("SELECT name, definition, condition FROM populations").fetchall()
    except Exception:
        return {}
    declared: dict[str, Population] = {}
    for name, definition, condition in rows:
        if not isinstance(name, str) or not name or name == "all" or not condition:
            continue
        try:
            db.execute(f"SELECT 1 FROM {base.source} WHERE ({condition}) LIMIT 1").fetchall()
        except Exception as exc:
            raise ValueError(f"分母 {name} 的筛选条件无法执行：{exc}") from None
        declared[name] = Population(definition or name, base.source, base.month, base.entity, condition)
    return declared


def summary_sql(population: Population, source: str, periods: list[str], count_rule=None) -> str:
    # 两期已验证为 YYYY-MM。交集按期次和原始主键计算，可识别数量相同但样本被替换的情况。
    start, end = periods
    check = join = ""
    if count_rule:
        # 使用登记的来源按原始主键复算，不能复用模型的关联或单位换算。
        check, join = count_rule.audit_sql()
    return f"""WITH samples AS MATERIALIZED ({source}),
        population AS MATERIALIZED (
            SELECT {population.month} AS period, {population.entity} AS entity
            FROM {population.source}
            WHERE {population.month} IN ('{start}', '{end}') AND ({population.condition})
        ), matched AS (
            SELECT period, entity FROM population INTERSECT SELECT period, entity FROM samples
        )
        SELECT s.period AS 期次, COUNT(*) AS 样本数, SUM(s.hit) AS 命中数, '无' AS 剔除组,
               COUNT(DISTINCT s.entity) AS 去重数,
               COUNT(CASE WHEN s.hit IN (0,1) THEN 1 END) AS 有效标记,
               (SELECT COUNT(*) FROM population p WHERE p.period=s.period) AS 应有样本数,
               (SELECT COUNT(*) FROM matched m WHERE m.period=s.period) AS 匹配样本数{check}
        FROM samples s {join} GROUP BY s.period ORDER BY s.period='{start}' DESC"""


def validate_sample(rows, periods, *, check_hits=False):
    if len(rows) != 2 or any(len(row) != 8 + check_hits for row in rows) or [r[0] for r in rows] != periods:
        raise ToolError("实际期次或分母核验列与两期要求不一致。检查筛选和日期格式，数据不足时请澄清。")
    for period, count, hits, _, unique, valid, expected, matched, *difference in rows:
        if count != unique or count != valid or count <= 0 or type(hits) is not int or not 0 <= hits <= count:
            raise ToolError("每期每个样本必须恰好一行，实体键不能为空，命中标记必须为整数 0 或 1。请修正关联或缺值。")
        if count != expected or matched != expected:
            raise ToolError(f"{period} 分母与独立核对的对象不符，应有 {expected}，实际 {count}，匹配 {matched}。"
                            "保留未命中记录，用原始主键，检查内连接、过滤条件和统计月份。")
        if check_hits and difference != [0]:
            raise ToolError(f"{period} 逐对象核对的命中结果不符，请按原始主键关联登记表并检查命中条件。")
