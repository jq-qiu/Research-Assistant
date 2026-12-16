"""在月度汇总中保留下单日覆盖和两个可复算的同期窗口。"""

from calendar import monthrange
from dataclasses import dataclass
from fractions import Fraction

from .periods import periods_sql


ORDER_MODES = {"decline", "late", "bad_review"}
AUDIT = """汇总附列 raw_days 为原表下单天数，active_days 和 last_day 为入选样本的下单天数和最后下单日。
through_n/value 为两期截至共同截止日的样本数和金额（分）或命中数，prior_n/value 截至前一天。
缺少样本不能证明数据丢失。同期复算方向改变或无法比较时，应认可暂停整月归因。"""


def summary_sql(scope: dict, samples: str) -> str:
    if scope["mode"] == "decline":
        totals = "COUNT(s.m) AS orders, COUNT(s.cents) AS priced, SUM(s.cents) AS cents, SUM(s.units) AS units"
        value = "s.cents"
    else:
        totals = "COUNT(s.hit) AS n, SUM(s.hit) AS hits, 1 AS complete"
        value = "s.hit"
    # 原表独立计数，避免将取消、缺评分等筛选条件造成的空白误判为源表没有记录。
    return f"""{periods_sql(scope)}, samples AS ({samples}),
    profile AS (
        SELECT p.seq, p.month, COUNT(DISTINCT s.d) AS active_days,
            CASE WHEN COUNT(s.m)=COUNT(s.d) THEN MAX(s.d) END AS last_day,
            MIN(MAX(s.d)) OVER () AS cutoff,
            (SELECT COUNT(DISTINCT date(order_purchase_timestamp)) FROM orders
             WHERE substr(order_purchase_timestamp,1,7)=p.month) AS raw_days
        FROM periods p LEFT JOIN samples s ON s.m=p.month GROUP BY p.seq,p.month
    )
    SELECT p.month, {totals}, p.raw_days, p.active_days, p.last_day,
        COUNT(CASE WHEN s.d<=p.cutoff THEN 1 END) AS through_n,
        SUM(CASE WHEN s.d<=p.cutoff THEN {value} END) AS through_value,
        COUNT(CASE WHEN s.d<p.cutoff THEN 1 END) AS prior_n,
        SUM(CASE WHEN s.d<p.cutoff THEN {value} END) AS prior_value
    FROM profile p LEFT JOIN samples s ON s.m=p.month
    GROUP BY p.seq,p.month ORDER BY p.seq"""


@dataclass(frozen=True)
class Profile:
    raw_days: int
    active_days: int
    last_day: int | None
    through_n: int
    through_value: int | None
    prior_n: int
    prior_value: int | None

    def valid(self, days: int, total: int, sales: bool) -> bool:
        if (not self.last_day or not 0 < self.active_days <= self.raw_days <= days
                or not self.active_days <= self.last_day <= days
                or not 0 <= self.prior_n <= self.through_n <= total):
            return False
        for n, value in (self.through, self.prior):
            if (value is None) != (n == 0) or (n and not sales and not 0 <= value <= n):
                return False
        return True

    @property
    def through(self):
        return self.through_n, self.through_value

    @property
    def prior(self):
        return self.prior_n, self.prior_value


@dataclass(frozen=True)
class Check:
    blocked: bool = False
    lines: tuple[str, ...] = ()


def empty_month(rows: list, population: str) -> str:
    for row in rows:
        if not row[1] and row[0]:
            if not row[-7]:
                return f"{row[0]} 原表没有下单记录，无法确认是零成交还是未覆盖，请核实数据范围。"
            return f"{row[0]} 原表有下单记录，但没有{population}，无法比较。请核实筛选口径。"
    return ""


def assess(mode: str, rows: list) -> Check:
    """在月份、样本和金额校验通过后调用。复购与留存有各自的观察期。"""
    if mode not in ORDER_MODES and mode != "ratio":
        return Check()
    sales = mode == "decline"
    expected = [monthrange(int(r[0][:4]), int(r[0][5:]))[1] for r in rows]
    profiles = [Profile(*r[-7:]) for r in rows]
    descriptions = []
    for row, days, p in zip(rows, expected, profiles, strict=True):
        if not p.valid(days, row[1], sales):
            return Check(True, ("下单日期或窗口统计异常，暂停整月归因，请核实原始记录。",))
        descriptions.append(f"{row[0]} 原表 {p.raw_days}/{days} 天，入选 {p.active_days} 天，最后下单日为 {p.last_day} 日")
    if all(p.active_days == days for p, days in zip(profiles, expected, strict=True)):
        return Check()

    lines = ["下单日覆盖（按自然月）", "。".join(descriptions) + "。"]
    if any(p.raw_days < days for p, days in zip(profiles, expected, strict=True)):
        lines.append("原表有日期没有下单记录，无法区分零成交与数据未覆盖。")
    if any(p.active_days < p.raw_days for p in profiles):
        lines.append("部分日期有下单记录，但没有符合口径的样本，不能据此断定数据丢失。")

    cutoff = min(p.last_day for p in profiles)

    def metric(n, value):
        return value if sales else Fraction(value, n)

    def sign(a, b):
        return (b > a) - (b < a)

    direction = sign(*(metric(r[1], r[3 if sales else 2]) for r in rows))
    changed = False
    comparable = True
    for day, samples in ((cutoff, [p.through for p in profiles]), (cutoff - 1, [p.prior for p in profiles])):
        if day < 1:
            continue
        label = f"两月均取 1–{day} 日"
        if any(not n for n, _ in samples):
            lines.append(f"{label}，至少一期没有样本，无法复算。")
            if day == cutoff:
                comparable = False
            continue
        a, b = (metric(n, value) for n, value in samples)
        changed |= sign(a, b) != direction
        if sales:
            change = f"{Fraction(b-a, a):+.2%}" if a else "基期为零，不计算增幅"
            lines.append(f"{label}，商品额 {Fraction(a, 100):,.2f} → {Fraction(b, 100):,.2f} 雷亚尔（{change}）。")
        else:
            pairs = " → ".join(f"{value:,}/{n:,}" for n, value in samples)
            trend = "上升" if b > a else "下降" if b < a else "持平"
            lines.append(f"{label}，命中数/样本数为 {pairs}，比率{trend}。")
    if changed or not comparable:
        reason = "涨跌方向随比较窗口改变" if changed else "共同窗口缺少可比样本"
        lines.append(f"{reason}，暂停整月归因。请核实数据截止时间，或改用覆盖稳定的月份。")
    else:
        lines.append("以上结果仅描述已有样本，最后下单日不代表当天数据完整。")
    return Check(changed or not comparable, tuple(lines))
