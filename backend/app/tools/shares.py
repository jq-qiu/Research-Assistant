"""根据同一批次之前的分组证据计算贡献率，保留选组和金额的来源。"""

import re
from fractions import Fraction

from pydantic import Field

from .base import Arguments, EvidenceContext, MissingEvidence, Output, ToolError
from .tabular import Table, evidence_number


class TopShare(Arguments):
    source_id: int = Field(ge=1, description="上一轮分组 aggregate_csv 的 evidence_id，不能引用总体")
    top_n: int = Field(ge=1, le=30, description="取数值最高的组数，并列时按组名升序取足指定数量")


_NUMBERS = {name: value for value, name in enumerate("一二三四五六七八九", 1)}
_NUMBERS["两"] = 2
_NUMBERS.update({prefix + "十" + suffix: tens * 10 + units
                 for tens, prefix in enumerate(("", "二", "三"), 1)
                 for units, suffix in enumerate(("", *"一二三四五六七八九"))
                 if tens * 10 + units <= 30})
_RANK = re.compile(r"(?:前|top)([0-9]{1,2}|[一二两三四五六七八九十]{1,3})(?![0-9一二两三四五六七八九十])", re.I)


def requested_rank(question: str) -> int | None:
    """只对明确要求一个前 N 名合计占比的问题加约束，保留一般统计和自由探索。"""
    text = re.sub(r"\s+", "", question)
    ranks = list(_RANK.finditer(text))
    if len(ranks) != 1 or re.search(r"分别|各自|各占|无需|不要|不用|不需要", text):
        return None
    rank = ranks[0]
    tail = text[rank.end():]
    if re.match(r"(?:个)?(?:天|周|月|年|季度|小时|%|％)", tail):
        return None
    if not re.search(r"占比|贡献率|份额|占(?:全部|总|整体)|占.*百分比", tail):
        return None
    word = rank[1]
    return int(word) if word.isdigit() else _NUMBERS.get(word)


def read_source(table: Table, evidence: tuple[dict, ...], source_id: int) -> dict:
    if source_id > len(evidence):
        raise MissingEvidence("先完成 aggregate_csv，等它返回 evidence_id 后再引用。")
    item = evidence[source_id - 1]
    if item["name"] != "aggregate_csv" or item.get("dataset_version") != table.version:
        raise ToolError("只允许引用本次数据范围内的 aggregate_csv 证据。")
    return item["data"]


def selection(source: dict | None, names: object) -> dict:
    """只使用原始聚合证据计算分子、分母和占比。"""
    if (not source or not source["metric"].get("group_by")
            or source["metric"]["operation"] not in {"sum", "sum_product", "count"}):
        raise ToolError("选组占比需要引用按组计算的可加指标，例如分组求和。")
    values = source["values"]
    if (type(names) is not list or not 1 <= len(names) <= len(values)
            or any(type(k) is not str or k not in values for k in names) or len(set(names)) != len(names)):
        raise ToolError("selected_groups 必须是输入中实际存在且不重复的分组名列表。")
    if any(v < 0 for v in values.values()) or not any(values.values()):
        raise ToolError("计算贡献率要求所有分组非负且总额大于零。")
    exact = {k: Fraction(str(v)) for k, v in values.items()}
    total = sum(exact.values())
    selected = sum(exact[k] for k in names)
    return {"selected_groups": names, "values": {
        "选中合计": evidence_number(selected),
        "全部合计": evidence_number(total),
        "占比（%）": round(float(100 * selected / total), 6),
    }}


def ranked_names(source: dict, n: int) -> list[str]:
    if not source["metric"].get("group_by"):
        raise ToolError("请先按列分组，不能用总体合计排出前几名。")
    values = source["values"]
    if n > len(values):
        raise ToolError("分组数量不足，请核对分组列和排名数量，必要时请求澄清。")
    return sorted(values, key=lambda name: (-values[name], name))[:n]


def top_share(table: Table, spec: TopShare, context: EvidenceContext) -> Output:
    required = requested_rank(context.question)
    if required is not None and spec.top_n != required:
        raise ToolError(f"问题要求前 {required} 名，请修正 top_n。")
    source = read_source(table, context.evidence, spec.source_id)
    names = ranked_names(source, spec.top_n)
    return Output(f"前 {spec.top_n} 名合计占比", {
        "check": "selection", "source_id": spec.source_id, "top_n": spec.top_n,
        "filters": source["metric"]["filters"], "input_rows": len(source["values"]),
        **selection(source, names),
    })
