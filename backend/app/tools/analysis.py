"""校验合成业务表，用固定查询计算指标，以有理数检查方向和贡献。"""

import csv
import hashlib
import io
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from pathlib import Path

import duckdb


@dataclass(frozen=True)
class Dataset:
    version: str
    rows: tuple[tuple[str, str, int, int], ...]
    missing: tuple[str, ...]


def load_table(path: Path) -> Dataset:
    content = path.read_bytes()
    version = hashlib.sha256(content).hexdigest()
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
    fields = reader.fieldnames or []
    if not fields or any(not field.strip() for field in fields) or len(fields) != len(set(fields)):
        raise ValueError("表头为空或存在重复列名")
    missing = tuple(sorted({"month", "visitor_type", "visits", "conversions"} - set(fields)))
    if missing:
        return Dataset(version, (), missing)

    rows = []
    keys = set()
    for row in reader:
        if None in row or None in row.values():
            raise ValueError(f"第 {reader.line_num} 行与表头列数不一致")
        month, group = row["month"].strip(), row["visitor_type"].strip()
        try:
            if len(month) != 7 or not month.isascii():
                raise ValueError
            datetime.strptime(month + "-01", "%Y-%m-%d")
        except ValueError:
            raise ValueError(f"第 {reader.line_num} 行月份应为 YYYY-MM") from None
        if not group or (month, group) in keys:
            raise ValueError(f"第 {reader.line_num} 行分组为空或月份与分组重复")
        keys.add((month, group))
        counts = [row[name].strip() for name in ("visits", "conversions")]
        if not all(x.isascii() and x.isdigit() and len(x) <= 18 for x in counts):
            raise ValueError(f"第 {reader.line_num} 行访问量与转化量必须为非负整数，最多 18 位")
        n, k = map(int, counts)
        if not n or k > n:
            raise ValueError(f"第 {reader.line_num} 行分母必须为正且转化量不能大于访问量")
        rows.append((month, group, n, k))
    if not rows:
        raise ValueError("没有数据行")
    return Dataset(version, tuple(rows), ())


def aggregate(table: Dataset, grouped: bool) -> dict:
    """所有列名和语句在代码里固定，只有数据值进入查询参数。"""
    with duckdb.connect(":memory:") as db:
        db.execute("CREATE TABLE facts(period VARCHAR, segment VARCHAR, n BIGINT, k BIGINT)")
        db.executemany("INSERT INTO facts VALUES (?, ?, ?, ?)", table.rows)
        totals = db.execute(
            "SELECT period, sum(n), sum(k) FROM facts GROUP BY period ORDER BY period"
        ).fetchall()
        months = {m: {"visits": n, "conversions": k} for m, n, k in totals}
        if grouped:
            for values in months.values():
                values["groups"] = {}
            for m, group, n, k in db.execute(
                "SELECT period, segment, n, k FROM facts ORDER BY period, segment"
            ).fetchall():
                months[m]["groups"][group] = {"visits": n, "conversions": k}
    return months


def rate(entry: dict) -> Fraction:
    return Fraction(entry["conversions"], entry["visits"])


def _require_comparable_groups(first: dict, last: dict) -> None:
    if not first.get("groups") or not last.get("groups"):
        raise ValueError("缺少分组数据，请先按访客类型汇总两期记录")
    if first["groups"].keys() != last["groups"].keys():
        raise ValueError("两期分组不一致，请先确认新增和消失分组的处理口径")


def reversal(first: dict, last: dict) -> bool:
    _require_comparable_groups(first, last)
    change = rate(last) - rate(first)
    return all((rate(last["groups"][g]) - rate(v)) * change < 0
               for g, v in first["groups"].items())


def decompose(first: dict, last: dict) -> dict:
    _require_comparable_groups(first, last)
    fixed = sum(Fraction(values["visits"], first["visits"]) * rate(last["groups"][g])
                for g, values in first["groups"].items())
    within = fixed - rate(first)
    mix = rate(last) - fixed
    # 独立按第二期转化率和权重变化复算构成项，最后才对显示值取舍。
    check = sum((Fraction(v["visits"], last["visits"])
                 - Fraction(first["groups"][g]["visits"], first["visits"])) * rate(v)
                for g, v in last["groups"].items())
    if check != mix or within + mix != rate(last) - rate(first):
        raise ArithmeticError("构成分解复算不一致")
    return {"fixed_pct": float(fixed * 100), "within_pp": float(within * 100),
            "mix_pp": float(mix * 100), "total_pp": float((within + mix) * 100)}


def verify_totals(table: Dataset, months: dict) -> None:
    expected = {}
    for m, _, n, k in table.rows:
        total = expected.setdefault(m, [0, 0])
        total[0] += n
        total[1] += k
    if expected != {m: [v["visits"], v["conversions"]] for m, v in months.items()}:
        raise ArithmeticError("月度汇总与原始行复算不一致")
