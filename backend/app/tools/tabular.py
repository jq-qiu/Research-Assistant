"""读取小型 CSV 快照，固定允许使用的数据范围，精确计算常用统计指标。"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from statistics import median
from typing import Literal

from pydantic import Field

from .base import Arguments, ToolError


_NUMBER = re.compile(r"[+-]?(?:[0-9]{1,16}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})")
MAX_CSV_BYTES = 1024 * 1024


class UndefinedRatio(ToolError):
    """已选范围的分母为零，继续计算前需要确认数据或统计范围。"""


@dataclass(frozen=True)
class Table:
    version: str
    columns: tuple[str, ...]
    rows: list[dict[str, str]]
    filters: dict[str, str] = field(default_factory=dict)

    def profile(self) -> dict:
        columns = {}
        for name in self.columns:
            values = [row[name] for row in self.rows if row[name]]
            numeric = bool(values) and all(_NUMBER.fullmatch(v) for v in values)
            columns[name] = {"kind": "number" if numeric else "text", "empty": len(self.rows) - len(values)}
        return {"rows": len(self.rows), "columns": columns, "filters": self.filters}

    def select(self, filters: dict[str, str]) -> Table:
        if not filters:
            return self
        for key, value in filters.items():
            if key not in self.columns:
                raise ToolError("筛选列不存在，请先查看表头。")
            if len(value) > 64 or not value.isprintable():
                raise ToolError("筛选值须为 64 字符以内的可打印文本。")
            if key in self.filters and value != self.filters[key]:
                raise ToolError("筛选条件与已固定的范围冲突，不能更改已固定条件。")
        rows = [row for row in self.rows if all(row[k] == v for k, v in filters.items())]
        if not rows:
            raise ToolError("筛选后没有数据，请核对条件或请求澄清。")
        return Table(self.version, self.columns, rows, self.filters | filters)


def load_csv(path: Path, *, filters: dict[str, str] | None = None) -> Table:
    with path.open("rb") as stream:
        return parse_csv(stream.read(MAX_CSV_BYTES + 1), filters=filters)


def parse_csv(raw: bytes, *, filters: dict[str, str] | None = None) -> Table:
    """文件上传与命令行使用同一份校验、筛选和版本计算逻辑。"""
    if len(raw) > MAX_CSV_BYTES:
        raise ValueError("通用分析仅接受不超过 1 MiB 的 CSV")
    if b"\0" in raw:
        raise ValueError("文件包含空字节，请使用 UTF-8 编码的 CSV")
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    columns = tuple(value.strip() for value in next(reader, []))
    if not 1 <= len(columns) <= 40 or len(set(columns)) != len(columns) or any(
        not c.isprintable() or not 1 <= len(c) <= 64 for c in columns
    ):
        raise ValueError("表头须有 1 至 40 个不重复的可打印列名，每个 1 至 64 字符")
    rows = []
    for fields in reader:
        if not fields:
            continue
        if len(fields) != len(columns):
            raise ValueError(f"第 {reader.line_num} 行与表头列数不一致")
        rows.append({name: value.strip() for name, value in zip(columns, fields, strict=True)})
        if len(rows) > 10000 or len(rows) * len(columns) > 100000:
            raise ValueError("通用分析最多支持 10000 行、10 万个数据单元格")
    if not rows:
        raise ValueError("没有数据行")
    # 同一 CSV 的不同授权范围不能复用会话和检查点中的数据。
    scope = json.dumps(filters or {}, sort_keys=True).encode()
    version = "general:" + hashlib.sha256(raw + b"\0" + scope).hexdigest()
    try:
        return Table(version, columns, rows).select(filters or {})
    except ToolError as exc:
        raise ValueError(str(exc)) from None


class Calculation(Arguments):
    operation: Literal["count", "distinct", "sum", "mean", "min", "max", "median", "sum_product", "ratio"]
    column: str | None = Field(default=None, description="统计列；count 统计行数时省略")
    other: str | None = Field(default=None, description="仅用于乘积求和的第二列或比率的分母列")
    group_by: str | None = Field(default=None, description="可选的单个分组列")
    filters: dict[str, str] = Field(default_factory=dict, max_length=4, description="各列精确匹配，条件取交集")


def _values(rows: list[dict], column: str) -> list[Fraction]:
    if any(not _NUMBER.fullmatch(r[column]) for r in rows):
        raise ToolError("计算列含空值或非常规数字，请检查列与筛选条件，不能擅自补零。")
    return [Fraction(r[column]) for r in rows]


def _aggregate(rows: list[dict], spec: Calculation) -> Fraction:
    if spec.operation == "count":
        return Fraction(len(rows))
    if spec.operation == "distinct":
        return Fraction(len({row[spec.column] for row in rows if row[spec.column]}))
    values = _values(rows, spec.column)
    if spec.operation == "sum_product":
        return sum(a * b for a, b in zip(values, _values(rows, spec.other), strict=True))
    if spec.operation == "ratio":
        denominator = sum(_values(rows, spec.other))
        if not denominator:
            raise UndefinedRatio(f"当前范围内存在“{spec.other}”合计为零的情况，比率未定义。请确认统计范围或补充数据。")
        return sum(values) / denominator
    if spec.operation == "mean":
        return sum(values) / len(values)
    return {"sum": sum, "min": min, "max": max, "median": median}[spec.operation](values)


def evidence_number(value: Fraction) -> int | float:
    """检查点要求整数在可序列化范围内，不能把超大整数静默改成浮点数。"""
    if value.denominator != 1:
        return float(value)
    if value.numerator.bit_length() > 63:
        raise ToolError("结果超出可保存的整数范围，请调整数据单位或缩小统计范围。")
    return value.numerator


def aggregate(table: Table, spec: Calculation) -> dict[str, int | float]:
    """直接计算声明的统计值，不要求模型另写等价的 Python 代码。"""
    if (spec.operation == "count") != (spec.column is None):
        raise ToolError("count 不填 column，其他指标必须指定 column。")
    if (spec.operation in {"sum_product", "ratio"}) != (spec.other is not None):
        raise ToolError("只有 sum_product 和 ratio 必须指定 other。")
    names = [spec.column, spec.other, spec.group_by]
    if any(name is not None and name not in table.columns for name in names):
        raise ToolError("分析字段不存在，先用 profile_csv 检查列名。")
    groups = defaultdict(list)
    for row in table.select(spec.filters).rows:
        key = row[spec.group_by] if spec.group_by else "总体"
        if not key or len(key) > 64 or not key.isprintable():
            raise ToolError("分组值为空、过长或含控制字符，请更换分组。")
        groups[key].append(row)
        if len(groups) > 30:
            raise ToolError("分组超过 30 个，请缩小范围。")
    values = {key: _aggregate(rows, spec) for key, rows in groups.items()}
    return {key: evidence_number(v)
            for key, v in sorted(values.items(), key=lambda pair: (-pair[1], pair[0]))}
