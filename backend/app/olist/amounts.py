"""按 SQLite 查询作用域追踪金额列，阻止一对多关联放大金额。"""

from dataclasses import dataclass
import re

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, find_all_in_scope, traverse_scope

from .catalog import AMOUNTS, TABLES


@dataclass(frozen=True)
class Relation:
    many: bool
    amounts: frozenset[str]
    repeated: frozenset[str] = frozenset()


SOURCES = {
    name: Relation(table.many_per_order, frozenset(
        a.total if name == "order_totals" else a.detail
        for a in AMOUNTS if name in {a.table, "order_totals"}
    ))
    for name, table in TABLES.items()
}
EMPTY = Relation(False, frozenset())
RETRY = ("关联后同一笔金额可能出现多次。请从 order_totals 取整单金额，或将明细分别按 order_id 汇总后再关联。"
         "仅筛选订单时可用 EXISTS。不能用 SUM(DISTINCT 金额) 修正。若要模拟支付重复，使用 paid_cents * items。")


def needs_allocation(question: str) -> bool:
    text = "".join(question.split())
    return (bool(re.search("按(?:商品)?品类|各(?:个)?品类|每个品类|按卖家|各卖家|每个卖家", text))
            and bool(re.search("支付(?:总)?金额|支付(?:总)?额|实付", text))
            and not re.search("按.+(?:比例|占比|分摊)|均摊|平分|全额计入|允许重复", text))


def single_detail(scope: Scope) -> str | None:
    """两表按订单关联且明确限定恰好一笔支付或一件商品时，整单金额只出现一次。"""
    sources = scope.selected_sources
    if len(sources) != 2 or not all(isinstance(s, exp.Table) for _, s in sources.values()):
        return None
    aliases = {s.name.lower(): alias.lower() for alias, (_, s) in sources.items()}
    table = next((t for t in ("payments", "order_items") if t in aliases), None)
    where = scope.expression.args.get("where")
    if "order_totals" not in aliases or not table or not where:
        return None
    join = scope.expression.args["joins"][0]
    on = join.args.get("on")
    using = [key.name.lower() for key in join.args.get("using", [])]
    if using != ["order_id"] and not (isinstance(on, exp.EQ)
            and all(isinstance(c, exp.Column) and c.name.lower() == "order_id" for c in (on.left, on.right))
            and {on.left.table.lower(), on.right.table.lower()} == set(aliases.values())):
        return None
    count = "payments" if table == "payments" else "items"
    conditions = where.this.flatten() if isinstance(where.this, exp.And) else [where.this]
    for condition in conditions:
        if (isinstance(condition, exp.EQ) and isinstance(condition.left, exp.Column)
                and condition.left.table.lower() in {"", aliases["order_totals"]}
                and condition.left.name.lower() == count and condition.right == exp.Literal.number(1)):
            return aliases[table]
    return None


def per_order(query: exp.Select) -> bool:
    group = query.args.get("group")
    if group and len(group.expressions) == 1:
        key = group.expressions[0]
        if isinstance(key, exp.Literal) and key.is_int:
            pos = int(key.this)
            if 1 <= pos <= len(query.selects):
                key = query.selects[pos-1].unalias()
        return isinstance(key, exp.Column) and key.name.lower() == "order_id"
    if query.args.get("distinct") and len(query.selects) == 1:
        key = query.selects[0].unalias()
        return isinstance(key, exp.Column) and key.name.lower() == "order_id"
    return False


def project(scope: Scope, inputs: dict[str, Relation]) -> tuple[Relation, str]:
    """金额随投影改名。只在当前层求和时拒绝，允许子查询先各自汇总。"""
    many = {alias for alias, src in inputs.items() if src.many}
    if many:
        many.discard(single_detail(scope))

    def fields(expr):
        for col in find_all_in_scope(expr, exp.Column, exp.Star):
            if isinstance(col, exp.Star) and isinstance(col.parent, exp.Column):
                continue
            owner = col.table.lower() if isinstance(col, exp.Column) else ""
            for alias, src in inputs.items():
                if owner and alias != owner:
                    continue
                names = src.amounts if col.is_star else src.amounts.intersection([col.name.lower()])
                for name in names:
                    yield name, bool(many - {alias}) or name in src.repeated

    for agg in scope.find_all(exp.Sum, exp.Avg, exp.Anonymous):
        if isinstance(agg, exp.Anonymous) and agg.name.lower() != "total":
            continue
        for _, repeated in fields(agg):
            if repeated or isinstance(agg.this, exp.Distinct):
                return EMPTY, RETRY

    amounts, repeated = set(), set()
    for index, item in enumerate(scope.expression.selects):
        if isinstance(item.unalias(), exp.Count):
            continue
        output = scope.outer_columns[index] if index < len(scope.outer_columns) else item.alias_or_name
        for name, risk in fields(item):
            label = name if item.is_star else output.lower()
            amounts.add(label)
            if risk:
                repeated.add(label)
    return Relation(bool(many) and not per_order(scope.expression), frozenset(amounts), frozenset(repeated)), ""


def amount_problem(fact: dict) -> str:
    """仅用于 Olist 的普通 SQL 交付。只读执行和证据保留不依赖这个检查。"""
    tables = fact.get("tables", [])
    if tables and not any(SOURCES[t].amounts for t in tables if t in SOURCES):
        return ""
    try:
        query = parse_one(fact["sql"], read="sqlite")
        relations = {}
        for scope in traverse_scope(query):
            if isinstance(scope.expression, exp.SetOperation):
                # 集合运算按位置对齐，输出名由第一支决定。
                amounts, repeated = set(), set()
                for branch in scope.set_operation_scopes:
                    src = relations[branch]
                    for name, output in zip(branch.expression.named_selects, scope.expression.named_selects, strict=False):
                        if name.lower() in src.amounts:
                            amounts.add(output.lower())
                        if name.lower() in src.repeated:
                            repeated.add(output.lower())
                relations[scope] = Relation(True, frozenset(amounts), frozenset(repeated))
                continue
            if not isinstance(scope.expression, exp.Select):
                relations[scope] = EMPTY
                continue
            sources = {alias.lower(): relations[src] if isinstance(src, Scope) else SOURCES.get(src.name.lower(), EMPTY)
                       for alias, (_, src) in scope.selected_sources.items()}
            relations[scope], error = project(scope, sources)
            if error:
                return error
    except (SqlglotError, RecursionError, ValueError, KeyError):
        return "无法核对金额的汇总粒度，请简化查询并按订单分别汇总明细。"
    return ""
