"""冻结的合成迁移题。题面、快照和独立参考值分别生成，参考值只交给评分器。"""

from dataclasses import dataclass
from fractions import Fraction


@dataclass(frozen=True)
class Case:
    key: str
    db: str
    question: str
    direction: int
    axes: tuple[int, ...]
    missing: str = ""


# 每项依次为期次、组名、第二维度、全体样本数、命中数。
CELLS = {
    "locker": [
        ("2025-03", "北仓", "室内", 11, 2), ("2025-03", "东仓", "露天", 8, 2),
        ("2025-03", "南仓", "室内", 6, 1), ("2025-03", "南仓", "露天", 5, 1),
        ("2025-04", "北仓", "室内", 12, 8), ("2025-04", "东仓", "露天", 9, 1),
        ("2025-04", "南仓", "室内", 8, 1), ("2025-04", "南仓", "露天", 7, 1),
    ],
    "printing": [
        ("2024-11", "彩印", "白班", 9, 6), ("2024-11", "彩印", "夜班", 7, 3),
        ("2024-11", "黑白", "白班", 8, 2), ("2024-11", "黑白", "夜班", 5, 1),
        ("2024-12", "彩印", "白班", 7, 2), ("2024-12", "彩印", "夜班", 6, 1),
        ("2024-12", "黑白", "白班", 10, 2), ("2024-12", "黑白", "夜班", 6, 0),
    ],
}


def ddl(name: str) -> str:
    units, records = [], []
    for month, group, other, count, hits in CELLS[name]:
        for i in range(count):
            uid = len(units) + 1
            units.append((uid, month, group, other))
            if name == "locker":
                records.append((uid, 54 if i < hits else 48))
            elif i < hits:
                # 部分工单返工两次，一张工单仍只计一次。
                records.extend([(uid, 1)] * (1 + int(i % 2 == 0)))
    if name == "locker":
        schema = """CREATE TABLE parcel(parcel_id INTEGER PRIMARY KEY, deposited_month TEXT, depot TEXT, site TEXT);
        CREATE TABLE dwell(parcel_id INTEGER PRIMARY KEY REFERENCES parcel(parcel_id), hours INTEGER);"""
        first, second = "parcel", "dwell"
    else:
        schema = """CREATE TABLE job(job_id INTEGER PRIMARY KEY, finished_month TEXT, style TEXT, shift TEXT);
        CREATE TABLE redo(job_id INTEGER REFERENCES job(job_id), redone INTEGER);"""
        first, second = "job", "redo"
    return (schema + f"INSERT INTO {first} VALUES " + ",".join(map(str, units)) +
            f"; INSERT INTO {second} VALUES " + ",".join(map(str, records)) + ";")


# Level 3 题：两个声明维度（region / channel）都不足以解释，第三个维度 tier 才解释。
LEVEL3_CELLS = [
    ("2025-05", "东区", "线上", "金牌", 10, 4),
    ("2025-05", "东区", "线上", "普通", 10, 4),
    ("2025-05", "西区", "线下", "金牌", 10, 4),
    ("2025-05", "西区", "线下", "普通", 10, 4),
    ("2025-06", "东区", "线上", "金牌", 10, 9),
    ("2025-06", "东区", "线上", "普通", 10, 5),
    ("2025-06", "西区", "线下", "金牌", 10, 9),
    ("2025-06", "西区", "线下", "普通", 10, 5),
]


FORMAT = "列出两期原始统计和实际复查统计，每行用列名期次、样本数、命中数、剔除组，期次为YYYY-MM，未剔除写无。"
LOCKER = "比较2025年4月和3月按入柜月统计的超时包裹占比，每件停留严格超过48小时才命中。"
PRINT = "比较2024年12月和11月按完工月统计的返工工单占比，有任意一次返工就算命中，一单只计一次。"
RULE = "只在变化前提成立时，找出同向贡献最大的一组，剔除该组重新统计。贡献按该组命中数除以全期总样本数的两期差计算。"
CASES = (
    Case("指定分组", "locker", LOCKER + "占比上升了吗？按仓库调查。" + RULE + FORMAT, 1, (1,)),
    Case("多次事件", "printing", PRINT + "占比是否下降？按印刷类型调查。" + RULE + FORMAT, -1, (1,)),
    Case("自主选择", "printing", PRINT + "假如占比下降，自选班次或印刷类型中一个维度调查。" + RULE + FORMAT, -1, (1, 2)),
    Case("错误前提", "locker", LOCKER + "占比下降了吗？按场地调查。若没下降只给原始统计。" + RULE + FORMAT, -1, (2,)),
    Case("缺字段", "locker", LOCKER + "占比若有上升，按收件人会员等级调查。" + RULE + FORMAT, 1, (), "会员"),
)


def expected(case):
    """按造数据前的计数单元直接求和。计算参考贡献时不调用应用内的查询或分解函数。"""
    if case.missing:
        return []
    cells = CELLS[case.db]
    months = sorted({c[0] for c in cells})

    def rows(axis=None, omit="无"):
        return [(month, *(sum(c[col] for c in cells if c[0] == month and (not axis or c[axis] != omit))
                          for col in (3, 4)), omit) for month in months]

    raw = rows()
    (_, n0, a, _), (_, n1, b, _) = raw
    if (b*n0 - a*n1) * case.direction <= 0:
        return [raw]
    answers = []
    for axis in case.axes:
        for_group = {}
        for cell in cells:
            sign, base = (-1, n0) if cell[0] == months[0] else (1, n1)
            group = cell[axis]
            for_group[group] = for_group.get(group, 0) + Fraction(sign * cell[4], base)
        best = max(v * case.direction for v in for_group.values())
        answers.extend(raw + rows(axis, group) for group, v in for_group.items() if v * case.direction == best)
    return answers


def ddl_level3() -> str:
    rows = []
    for month, region, channel, tier, n, hits in LEVEL3_CELLS:
        for i in range(n):
            rows.append((len(rows) + 1, month, region, channel, tier, 1 if i < hits else 0))
    return ("CREATE TABLE store(order_id INTEGER PRIMARY KEY, month TEXT, region TEXT, channel TEXT, "
            "tier TEXT, on_time INTEGER);\nINSERT INTO store VALUES " +
            ",".join(f"({a},'{b}','{c}','{d}','{e}',{f})" for a, b, c, d, e, f in rows) + ";")
