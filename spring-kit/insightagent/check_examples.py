"""复算两个合成案例的数值基准，不调用模型，不代替对 Agent 的评测。"""

import csv
from calendar import monthrange
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MONTHS = ("2026-06", "2026-07")


def rows(filename):
    required = {
        "daily_steps.csv": {"date", "steps"},
        "device_events.csv": {"date", "event", "note"},
        "segments.csv": {"month", "visitor_type", "visits", "conversions"},
    }
    with (ROOT / filename).open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        missing = required[filename].difference(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{filename} 请补充缺少的列 {', '.join(sorted(missing))}")
        return list(reader)


def change(before, after):
    return 100 * (after / before - 1)


def step_case():
    records = {}
    for row in rows("daily_steps.csv"):
        day = date.fromisoformat(row["date"])
        if day in records:
            raise ValueError(f"同一日期有重复记录，需先核对来源 {day}")
        raw = row["steps"].strip()
        records[day] = int(raw) if raw else None

    measured, zero_fill = [], []
    for month in MONTHS:
        year, number = map(int, month.split("-"))
        days = monthrange(year, number)[1]
        dates = [date(year, number, i) for i in range(1, days + 1)]
        missing = [d for d in dates if records.get(d) is None]
        values = [records[d] for d in dates if records.get(d) is not None]
        if not values:
            raise ValueError(f"{month} 没有可计算的步数记录")
        measured.append(sum(values) / len(values))
        zero_fill.append(sum(values) / days)
        print(f"{month} 有记录 {len(values)}/{days} 天，合计 {sum(values)} 步，有记录日均 {measured[-1]:,.2f} 步")
        print("缺测日期", ", ".join(str(d) for d in missing) or "无")
    print(f"按有记录日均值比较 {change(*measured):+.2f}%")
    print(f"假设两个月的缺测日都走了零步 {change(*zero_fill):+.2f}%")
    events = rows("device_events.csv") if (ROOT / "device_events.csv").is_file() else []
    if not events:
        print("缺少设备日志，不能判断缺测原因")
    for event in events:
        print(event["date"], event["event"], event["note"])


def conversion_case():
    groups = {m: {} for m in MONTHS}
    for row in rows("segments.csv"):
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
        print()
        step_case()
    except ValueError as error:
        raise SystemExit(str(error)) from error
