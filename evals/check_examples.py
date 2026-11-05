"""用 Python 标准库独立复算转化率样例，作为分析工具的对照。"""

import csv
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
MONTHS = ("2026-06", "2026-07")


def rows():
    required = {"month", "visitor_type", "visits", "conversions"}
    with (EXAMPLES / "segments.csv").open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = required.difference(reader.fieldnames or ())
        if missing:
            raise ValueError(f"请补充缺少的列 {', '.join(sorted(missing))}")
        yield from reader


def conversion_case():
    groups = {m: {} for m in MONTHS}
    for row in rows():
        m, label = row["month"], row["visitor_type"]
        n, k = int(row["visits"]), int(row["conversions"])
        if label in groups[m] or not 0 <= k <= n or n == 0:
            raise ValueError(f"请检查分组是否唯一、转化次数和分母是否有效 {m} {label}")
        groups[m][label] = n, k

    weights, rates, totals = {}, {}, {}
    for m in MONTHS:
        total = sum(n for n, _ in groups[m].values())
        if not total:
            raise ValueError(f"{m} 没有访问量")
        weights[m] = {g: n / total for g, (n, _) in groups[m].items()}
        rates[m] = {g: k / n for g, (n, k) in groups[m].items()}
        totals[m] = sum(k for _, k in groups[m].values()) / total
        print(f"{m} 整体转化率 {totals[m]:.2%}")
        for g in groups[m]:
            print(f"{g} 流量占比 {weights[m][g]:.0%}，组内转化率 {rates[m][g]:.2%}")
    before, after = MONTHS
    if groups[before].keys() != groups[after].keys():
        raise ValueError("两期分组不一致，需先确定新增和消失分组的处理方法")
    # 先固定首月访客结构，再替换为次月结构。分解顺序会影响贡献分配。
    fixed = sum(weights[before][g] * rates[after][g] for g in groups[before])
    print(f"按首月流量权重计算次月转化率 {fixed:.2%}")
    print(f"组内转化率变化贡献 {(fixed - totals[before]) * 100:+.2f} 个百分点")
    print(f"流量结构变化贡献 {(totals[after] - fixed) * 100:+.2f} 个百分点")
    print(f"合计变化 {(totals[after] - totals[before]) * 100:+.2f} 个百分点")


if __name__ == "__main__":
    try:
        conversion_case()
    except ValueError as error:
        raise SystemExit(str(error)) from error
