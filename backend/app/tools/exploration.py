"""把范围受控的输入传给无状态沙箱。脚本不能自行决定核验等级。"""

import math

from pydantic import Field

from .base import Arguments, Output, ToolError
from .sandbox import run_python
from .shares import ranked_names, read_source, selection
from .tabular import Table


class Exploration(Arguments):
    purpose: str = Field(min_length=1, max_length=100, description="沿用用户问题里的完整指标名，保留单位，不含结论")
    code: str = Field(min_length=1, max_length=4096, description="受限 Python，最后一行写结果表达式，不用 print")
    source_id: int | None = Field(default=None, ge=1, description="可引用上一批 aggregate_csv 返回的 evidence_id")
    filters: dict[str, str] = Field(default_factory=dict, max_length=4, description="仅用于原表，程序先做等值筛选")


def _numbers(result: object) -> dict:
    if type(result) in (int, float):
        result = {"结果": result}
    if type(result) is not dict or not 1 <= len(result) <= 30:
        raise ToolError("最后一行应为数字或含 1 至 30 个数值的字典，不能返回原始表格。")
    for name, value in result.items():
        if type(name) is not str or not name.isprintable() or not name.strip() or len(name) > 64:
            raise ToolError("指标名应为 1 至 64 字符的可打印文本。")
        if type(value) is int and value.bit_length() <= 63:
            continue
        if type(value) is not float or not math.isfinite(value):
            raise ToolError("指标值须为有限数值，不接受布尔值、超大整数、文本或嵌套数据。")
    return result


async def explore(table: Table, spec: Exploration, evidence: tuple[dict, ...], *,
                  docker: bool = False, top_n: int | None = None) -> Output:
    if not spec.purpose.strip() or not spec.purpose.isprintable():
        raise ToolError("计算目的必须是单行可打印文本。")
    source = None
    if spec.source_id is None:
        if top_n is not None:
            raise ToolError("前几名合计占比需要按组汇总，请先调用 aggregate_csv，再调用 top_share。")
        view = table.select(spec.filters)
        rows, filters = view.rows, view.filters
    else:
        if spec.filters:
            raise ToolError("引用已汇总的证据时不能再指定原表筛选条件。")
        source = read_source(table, evidence, spec.source_id)
        rows = [{"group": k, "value": v} for k, v in source["values"].items()]
        filters = source["metric"]["filters"]

    if docker:
        from .docker_sandbox import run_docker
        result = await run_docker(spec.code, rows)
    else:
        result = await run_python(spec.code, rows)
    data = {"purpose": spec.purpose, "source_id": spec.source_id, "input_rows": len(rows),
            "filters": filters, "sandbox": "docker" if docker else "monty"}
    if type(result) is dict and "selected_groups" in result:
        if len(result) != 1:
            raise ToolError("选组时只返回 selected_groups，金额和占比由程序根据原证据计算。")
        data.update(selection(source, result["selected_groups"]), check="selection")
        if top_n is not None:
            expected = ranked_names(source, top_n)
            if set(data["selected_groups"]) != set(expected):
                raise ToolError(f"脚本选组与前 {top_n} 名不符，请用 top_share 计算。")
            data.update(selected_groups=expected, top_n=top_n)
    else:
        if top_n is not None:
            raise ToolError(f"不能直接提交百分比，请用 top_share 引用本次汇总，top_n 填 {top_n}。")
        data.update(values=_numbers(result), check="structure_only")
    return Output(spec.purpose, data)
