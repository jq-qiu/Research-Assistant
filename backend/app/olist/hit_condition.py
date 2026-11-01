"""从用户原句核对单一数字门槛，复杂业务条件仍需语义审查。"""

from decimal import Decimal
import re

from sqlglot import exp

from app.tools.base import ToolError


WORDS = {
    "严格超过": ">", "严格大于": ">", "大于": ">", "超过": ">", "高于": ">",
    "至少": ">=", "不低于": ">=", "不少于": ">=", "大于等于": ">=",
    "至多": "<=", "不超过": "<=", "不高于": "<=", "小于等于": "<=",
    "严格小于": "<", "小于": "<", "低于": "<", "少于": "<",
    ">=": ">=", "<=": "<=", ">": ">", "<": "<", "≥": ">=", "≤": "<=",
}
BOUND = re.compile(r"(?<![未没不])(" + "|".join(sorted(WORDS, key=len, reverse=True)) +
                   r")(\d+(?:\.\d+)?)(?![\d.%％]|个?百分点|次查询|个维度)")
OPS = {exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<="}
REVERSE = {">": "<", "<": ">", ">=": "<=", "<=": ">="}


def threshold(text):
    matches = {(WORDS[word], Decimal(number)) for word, number in BOUND.findall("".join(text.split()))}
    return next(iter(matches)) if len(matches) == 1 else None


def predicate(node):
    # 只接受直接比较或显式的真为 1、假为 0，不在整棵树里搜索碰巧正确的子表达式。
    while isinstance(node, (exp.Paren, exp.Cast)):
        node = node.this
    if isinstance(node, exp.Case):
        branches = node.args["ifs"]
        if node.this or len(branches) != 1 or str(node.args.get("default")) != "0":
            return None
        node = branches[0]
    if isinstance(node, exp.If):
        if str(node.args["true"]) != "1" or str(node.args.get("false", 0)) != "0":
            return None
        node = node.this
    if isinstance(node, exp.Coalesce) and [str(v) for v in node.expressions] == ["0"]:
        node = node.this
    while isinstance(node, exp.Paren):
        node = node.this
    op = OPS.get(type(node))
    if op:
        if isinstance(node.right, exp.Literal) and node.right.is_number and node.left.find(exp.Column):
            return op, Decimal(node.right.this), node.left
        if isinstance(node.left, exp.Literal) and node.left.is_number and node.right.find(exp.Column):
            return REVERSE[op], Decimal(node.left.this), node.right
    return None


def check_threshold(question, definition, hit):
    # 题面单独写明的边界优先，不能通过省略或更换摘录改变它。
    boundary = threshold(question) or threshold(definition)
    actual = predicate(hit)
    if boundary and (not actual or actual[:2] != boundary):
        op, value = boundary
        raise ToolError(f"命中条件应为 {op} {value}，请将 hit 写成直接比较或 CASE WHEN 条件 THEN 1 ELSE 0 END。")
