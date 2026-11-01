"""用数据提供者登记的字段、实体和单位核对单个数值指标。"""

from dataclasses import dataclass
from fractions import Fraction
import re

from sqlglot import exp
from sqlglot.lineage import lineage

from app.tools.base import NeedsInput, ToolError

from .hit_condition import BOUND, REVERSE, WORDS, predicate


UNITS = {
    "毫秒": ("time", Fraction(1, 1000)), "秒": ("time", Fraction(1)),
    "分钟": ("time", Fraction(60)), "小时": ("time", Fraction(3600)), "天": ("time", Fraction(86400)),
    "元": ("CNY", Fraction(1)), "分": ("CNY", Fraction(1, 100)),
    "雷亚尔": ("BRL", Fraction(1)), "分（雷亚尔）": ("BRL", Fraction(1, 100)),
    "件": ("items", Fraction(1)), "笔": ("payments", Fraction(1)),
}


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def number(value) -> str:
    value = Fraction(value)
    return str(value.numerator) if value.denominator == 1 else f"({value.numerator}.0/{value.denominator})"


def audit_sql(table, entity, field, op, value, *, missing_zero=False, detail=None):
    """detail=(表, 实体列, 聚合表达式, 别名) 时从原始明细逐单复算，与查询使用的预聚合表相互独立。"""
    column = f"trusted.{quoted(field)}"
    guard = f"trusted.{quoted(entity)} IS NULL OR "
    if missing_zero:
        # 明细表里没有该对象的行等价于 0，不能当作缺失而记为差异。
        column = f"COALESCE({column},0)"
        guard = ""
    condition = f"({column} {op} {number(value)})"
    check = (f", COUNT(CASE WHEN {guard}s.hit IS NOT {condition} "
             "THEN 1 END) AS 命中差异数")
    if detail:
        table, entity, expression, alias = detail
        source = (f"(SELECT {quoted(entity)} AS {quoted(entity)}, {expression} AS {quoted(alias)} "
                  f"FROM {quoted(table)} GROUP BY {quoted(entity)})")
        field = alias
    else:
        source = quoted(table)
    join = f"LEFT JOIN {source} trusted ON trusted.{quoted(entity)}=s.entity"
    return check, join


def floating(node):
    return any(isinstance(part, exp.Literal) and part.is_number and any(c in part.this.lower() for c in (".", "e"))
               or isinstance(part, exp.Cast) and part.args["to"].sql().upper() in {"FLOAT", "DOUBLE", "REAL"}
               for part in node.walk())


def linear(node):
    """只化简单字段的线性换算，不执行模型表达式，也不按字段名猜测单位。"""
    if isinstance(node, exp.Paren):
        return linear(node.this)
    if isinstance(node, exp.Cast) and node.args["to"].sql().upper() in {"FLOAT", "DOUBLE", "REAL"}:
        return linear(node.this)
    if isinstance(node, exp.Coalesce) and [str(v) for v in node.expressions] == ["0"]:
        return linear(node.this)
    if isinstance(node, exp.Column):
        return node, Fraction(1), Fraction(0)
    if isinstance(node, exp.Literal) and node.is_number:
        return None, Fraction(0), Fraction(node.this)
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
        a, x, b = linear(node.left)
        c, y, d = linear(node.right)
        if isinstance(node, (exp.Add, exp.Sub)) and (a is None or c is None or a == c):
            sign = -1 if isinstance(node, exp.Sub) else 1
            return a if a is not None else c, x + sign*y, b + sign*d
        if isinstance(node, exp.Mul) and (a is None or c is None):
            return (a, x*d, b*d) if c is None else (c, y*b, d*b)
        if isinstance(node, exp.Div) and c is None and d:
            if not floating(node):
                raise ToolError("单位换算请使用实数除法，例如字段 / 60.0，避免整数除法改变临界值。")
            return a, x/d, b/d
    raise ToolError("请用登记字段的直接比较或线性单位换算生成 hit，复杂表达式需要明确计算口径。")


@dataclass(frozen=True)
class MeasurementRule:
    label: str
    table: str
    entity: str
    field: str
    unit: str
    op: str
    value: Fraction
    audit: dict | None = None

    def describe(self):
        result = {"entity": f"{self.table}.{self.entity}", "field": f"{self.table}.{self.field}",
                  "unit": self.unit, "condition": f"{self.op} {number(self.value)}", "label": self.label}
        if self.audit:
            result["independent"] = True
        return result

    def audit_sql(self):
        detail = None
        if self.audit:
            table, column = self.audit["table"], self.audit["column"]
            detail = (table, self.audit["entity"], f"SUM({quoted(column)})", self.field)
            # 明细表里没有某实体的行等价于该实体明细合计为 0，不能当作缺失。
            return audit_sql(self.table, self.entity, self.field, self.op, self.value,
                             missing_zero=True, detail=detail)
        return audit_sql(self.table, self.entity, self.field, self.op, self.value)

    @property
    def independent(self) -> bool:
        return bool(self.audit)

    def matches_source(self, root, column):
        # SQLGlot 负责跨查询追踪。中间层只允许原列透传和改名，不能提前聚合或替换值。
        for node in root.walk():
            if isinstance(node.expression, exp.Table):
                return (node.expression.name.casefold() == self.table.casefold()
                        and column.name.casefold() == self.field.casefold())
            if node is not root:
                column = node.expression.unalias()
            if len(node.downstream) != 1 or not isinstance(column, exp.Column):
                return False
        return False

    def validate(self, query, catalog):
        actual = predicate(query.selects[2].unalias())
        if not actual:
            raise ToolError("请把 hit 写成登记字段与数字门槛的比较，或对应的 0/1 CASE 表达式。")
        op, value, expression = actual
        column, scale, offset = linear(expression)
        schema = {table: dict.fromkeys(columns, "UNKNOWN") for table, columns in catalog.column_names().items()}
        root = lineage("hit", query, dialect="sqlite", schema=schema, validate_qualify_columns=True)
        if not self.matches_source(root, column):
            raise ToolError(f"{self.label}需来自登记字段 {self.table}.{self.field}，中间查询只能透传或改名。")
        if scale < 0:
            op = REVERSE[op]
        if not scale or (op, (Fraction(value)-offset)/scale) != (self.op, self.value):
            raise ToolError(f"{self.label}按存储单位应为 {self.table}.{self.field} {self.op} {number(self.value)}（{self.unit}），请核对换算和严格边界。")


def measurement_rule(catalog, task, question):
    if not catalog.measurements:
        return None
    # 只看指标、命中摘录和紧邻门槛的原文字段，避免把单独要求的分组字段当作命中字段。
    text = "".join(question.split()).casefold()
    labels = ["".join(label.split()).casefold() for label in (task.metric, task.hit_definition)]
    bounds = [clause[:match.start()] for clause in re.split(r"[，,。；;！？]", text)
              if (match := BOUND.search(clause))]
    matches = []
    for meta in catalog.measurements.values():
        terms = [term.casefold() for term in (meta["label"], meta["column"], *meta["terms"]) if term]
        if (any(term in label for label in labels for term in terms)
                or any(prefix.endswith(term) for prefix in bounds for term in terms)):
            matches.append(meta)
    if not matches:
        return None
    if len(matches) != 1:
        raise NeedsInput("命中条件对应多个登记指标，请明确一个字段和数量门槛。")
    meta = matches[0]
    if meta["unit"] not in UNITS:
        raise NeedsInput(f"{meta['label']}的存储单位未登记，请由数据提供者补充单位后再比较。")
    columns = catalog.column_names().get(meta["table"], set())
    if not {meta["column"].lower(), meta["entity"].lower()} <= columns:
        raise NeedsInput(f"{meta['label']}登记的字段或实体主键不在当前数据中，请核对数据字典。")
    quantities = set()
    for text in (question, task.hit_definition):
        text = "".join(text.split())
        for match in BOUND.finditer(text):
            suffix = text[match.end():]
            unit = next((u for u in sorted(UNITS, key=len, reverse=True) if suffix.startswith(u)), None)
            quantities.add((WORDS[match[1]], Fraction(match[2]), unit))
        if quantities:
            break
    if len(quantities) != 1:
        raise NeedsInput(f"请明确{meta['label']}的一个数字门槛和单位。")
    op, value, unit = quantities.pop()
    kind, factor = UNITS[meta["unit"]]
    if unit not in UNITS or UNITS[unit][0] != kind:
        raise NeedsInput(f"请确认{meta['label']}门槛的单位，存储单位为{meta['unit']}，不同量纲或币种不能直接比较。")
    audit = meta.get("audit")
    if audit and not ({audit["entity"], audit["column"]}
                      <= catalog.column_names().get(audit["table"], set())):
        audit = None
    return MeasurementRule(meta["label"], meta["table"], meta["entity"], meta["column"], meta["unit"],
                           op, value*UNITS[unit][1]/factor, audit)
