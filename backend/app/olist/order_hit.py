"""订单计数指标的可信来源和逐单核对规则。"""

from dataclasses import dataclass
from decimal import Decimal
import re

from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from app.tools.base import NeedsInput, ToolError

from .hit_condition import BOUND, predicate, threshold
from .measurement import audit_sql


@dataclass(frozen=True)
class CountRule:
    field: str
    unit: str
    op: str
    value: Decimal

    def describe(self) -> dict:
        return {"entity": "orders.order_id", "field": f"order_totals.{self.field}",
                "unit": self.unit, "condition": f"{self.op} {self.value}", "independent": True}

    def audit_sql(self):
        # 从原始明细表按订单重新计数，与查询读取的 order_totals 相互独立。
        table = "order_items" if self.field == "items" else "payments"
        return audit_sql("order_totals", "order_id", self.field, self.op, self.value, missing_zero=True,
                         detail=(table, "order_id", "COUNT(*)", self.field))

    def validate(self, query: exp.Select):
        # 要求直接读取已按订单分别汇总的商品和支付，拒绝同名别名及再次加总。
        scope = traverse_scope(query)[-1]
        tables = {alias.lower(): src.name.lower() for alias, (_, src) in scope.selected_sources.items()
                  if isinstance(src, exp.Table)}
        entity = query.selects[1].unalias()
        if (not isinstance(entity, exp.Column) or entity.name.lower() != "order_id"
                or (entity.table and tables.get(entity.table.lower()) != "orders")):
            raise ToolError("统计实体必须直接使用 orders.order_id。")
        actual = predicate(query.selects[2].unalias())
        if not actual or actual[:2] != (self.op, self.value):
            raise ToolError(f"请按订单比较 {self.field} {self.op} {self.value}。")
        field = actual[2]
        if isinstance(field, exp.Coalesce) and [str(v) for v in field.expressions] == ["0"]:
            field = field.this
        if (not isinstance(field, exp.Column) or field.name.lower() != self.field
                or not all(isinstance(src, exp.Table) for _, src in scope.selected_sources.values())
                or "orders" not in tables.values() or "order_totals" not in tables.values()
                or (field.table and tables.get(field.table.lower()) != "order_totals")):
            raise ToolError(f"请直接从 order_totals.{self.field} 读取每单计数（{self.unit}），按 order_id 关联。")


def order_count(catalog, task, question: str, *, population_locked: bool = False) -> CountRule | None:
    if not catalog.official_olist:
        return None
    text = "".join(question.split())
    label = task.metric + task.hit_definition
    # 只在命中定义或明确的订单指标上绑定，避免把“按订单件数分组”误作分子。
    items = bool(re.search(r"多件|商品件数|订单件数", label) or re.search(r"多件订单|件数(?:大于|超过|至少|[>≥])", text))
    payments = bool(re.search(r"多笔支付|支付笔数", label)
                    or re.search(r"多笔支付订单|支付笔数(?:大于|超过|至少|[>≥])", text))
    if not (items or payments):
        return None
    if items and payments:
        raise NeedsInput("请明确按商品件数还是支付笔数判断订单命中。")
    field, unit = ("items", "件") if items else ("payments", "笔")
    if len(set(BOUND.findall(text))) > 1:
        raise NeedsInput("存在多个数量条件，请明确一个订单计数门槛。")
    boundary = threshold(text) or threshold(task.hit_definition)
    if not boundary:
        if not re.search("多件" if items else "多笔支付", text + label):
            raise NeedsInput(f"请明确订单命中的数量门槛，单位为{unit}。")
        boundary = (">", Decimal(1))
    for match in BOUND.finditer(text):
        suffix = text[match.end():]
        if suffix.startswith(("件", "笔", "元", "小时", "天", "次", "雷亚尔")) and not suffix.startswith(unit):
            raise ToolError(f"请确认计数条件的单位，应使用{unit}。")
    # 继承路径已经逐项合并筛选，沿用完整分母，避免短追问抹去明细或有效日期限制。
    if population_locked:
        return CountRule(field, unit, *boundary)
    if re.search(r"(?:已签收|已送达)(?:且|并|又)?(?:含有|有|包含|存在)(?:商品|订单)?明细", text):
        if task.population != "delivered_items":
            raise ToolError("已签收且有商品明细的订单必须使用 delivered_items 分母。")
    elif "已签收" in text:
        if task.population != "delivered" and not re.search(r"明细|评分|送达日期", text):
            raise ToolError("仅要求已签收订单时必须使用 delivered 分母。")
    elif re.search(r"(?:所有|全部)订单", text) and task.population != "all":
        raise ToolError("全部订单必须使用 all 分母。")
    return CountRule(field, unit, *boundary)
