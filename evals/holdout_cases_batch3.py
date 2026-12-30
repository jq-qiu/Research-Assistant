"""第三批留出题：三个新库各 6 题（反向比较、同比、环比、错误前提、反向期间、缺字段）。

数据与第一、二批同构：每月 4 条、两个组各 2 条，直接沿用同一套评分器与独立计数。
题目由固定的月度计数和规则生成，避免手写期望值时抄错方向。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Trial:
    key: str
    db: str
    question: str
    periods: tuple[str, str]
    direction: str
    session: str = ""
    missing: str = ""


SCHEMAS_BATCH3 = {
    "canteen": """
        CREATE TABLE meal(meal INTEGER PRIMARY KEY, meal_month TEXT, stall TEXT, wait_minutes INTEGER);
        INSERT INTO meal VALUES
        (1,'2025-03','面档',15),(2,'2025-03','面档',5),(3,'2025-03','饭档',4),(4,'2025-03','饭档',9),
        (5,'2026-03','面档',12),(6,'2026-03','面档',18),(7,'2026-03','饭档',11),(8,'2026-03','饭档',3),
        (9,'2026-04','面档',7),(10,'2026-04','面档',9),(11,'2026-04','饭档',4),(12,'2026-04','饭档',6);
    """,
    "parcel": """
        CREATE TABLE shipment(parcel INTEGER PRIMARY KEY, sent_month TEXT, depot TEXT);
        CREATE TABLE scan(parcel INTEGER REFERENCES shipment(parcel), kind TEXT);
        INSERT INTO shipment VALUES
        (1,'2025-07','北仓'),(2,'2025-07','北仓'),(3,'2025-07','南仓'),(4,'2025-07','南仓'),
        (5,'2026-07','北仓'),(6,'2026-07','北仓'),(7,'2026-07','南仓'),(8,'2026-07','南仓'),
        (9,'2026-08','北仓'),(10,'2026-08','北仓'),(11,'2026-08','南仓'),(12,'2026-08','南仓');
        INSERT INTO scan VALUES
        (1,'正常'),(2,'正常'),(3,'正常'),(4,'正常'),
        (5,'延误'),(5,'延误'),(6,'正常'),(7,'延误'),(8,'正常'),
        (9,'延误'),(10,'正常'),(11,'正常'),(12,'正常');
    """,
    "library": """
        CREATE TABLE loan(loan INTEGER PRIMARY KEY, borrow_month TEXT, desk TEXT, overdue INTEGER);
        INSERT INTO loan VALUES
        (1,'2024-11','东窗',1),(2,'2024-11','东窗',0),(3,'2024-11','西窗',1),(4,'2024-11','西窗',0),
        (5,'2025-11','东窗',1),(6,'2025-11','东窗',1),(7,'2025-11','西窗',1),(8,'2025-11','西窗',0),
        (9,'2025-12','东窗',1),(10,'2025-12','东窗',0),(11,'2025-12','西窗',0),(12,'2025-12','西窗',0);
    """,
}

# 每期按 GROUPS_BATCH3 顺序的逐组命中数（每组 2 条，每期共 4 条）
COUNTS_BATCH3 = {
    "canteen": {"2025-03": (1, 0), "2026-03": (2, 1), "2026-04": (0, 0)},
    "parcel": {"2025-07": (0, 0), "2026-07": (1, 1), "2026-08": (1, 0)},
    "library": {"2024-11": (1, 1), "2025-11": (2, 1), "2025-12": (1, 0)},
}
GROUPS_BATCH3 = {
    "canteen": ("面档", "饭档"),
    "parcel": ("北仓", "南仓"),
    "library": ("东窗", "西窗"),
}

# db -> (题目前缀, 分组名, 三个中文月份, 口径句, 缺失字段)
_META = {
    "canteen": (
        "餐厅", "档口",
        ("2025年3月", "2026年3月", "2026年4月"),
        "按用餐月统计的等餐超时单占比，每份餐等餐严格超过10分钟算超时。若成立按档口调查。",
        "会员等级",
    ),
    "parcel": (
        "包裹", "仓库",
        ("2025年7月", "2026年7月", "2026年8月"),
        "按寄出月统计的延误包裹占比，每个包裹只计一次，有一条或多条延误记录就命中。若成立按仓库调查。",
        "司机工龄",
    ),
    "library": (
        "借阅", "窗口",
        ("2024年11月", "2025年11月", "2025年12月"),
        "按借出月统计的逾期未还借阅占比，overdue=1 表示逾期。若成立按窗口调查。",
        "供应商",
    ),
}

_MONTHS = {
    "canteen": ("2025-03", "2026-03", "2026-04"),
    "parcel": ("2025-07", "2026-07", "2026-08"),
    "library": ("2024-11", "2025-11", "2025-12"),
}


def _hits(db: str, month: str) -> int:
    return sum(COUNTS_BATCH3[db][month])


def _direction(db: str, old: str, new: str) -> str:
    return "up" if _hits(db, new) > _hits(db, old) else "down"


def _flip(direction: str) -> str:
    return "down" if direction == "up" else "up"


def _word(direction: str) -> str:
    return "上升" if direction == "up" else "下降"


def _build_trials() -> tuple[Trial, ...]:
    trials = []
    for db, (prefix, group_name, months, metric, missing) in _META.items():
        a, b, c = months
        a_code, b_code, c_code = _MONTHS[db]
        d_ab = _direction(db, a_code, b_code)
        d_bc = _direction(db, b_code, c_code)
        d_ac = _direction(db, a_code, c_code)
        # 反向比较：题面写「A 比 B」，评分期间按基准 B、主体 A；方向取真实变化的反向措辞。
        rev = _flip(d_ab)
        trials.append(Trial(f"{prefix}-反向比较", db, f"{a}比{b}{_word(rev)}了吗？{metric}",
                            (b_code, a_code), rev))
        trials.append(Trial(f"{prefix}-同比", db, f"{b}同比{_word(d_ab)}了吗？{metric}",
                            (a_code, b_code), d_ab))
        trials.append(Trial(f"{prefix}-环比", db, f"{c}环比{_word(d_bc)}了吗？{metric}",
                            (b_code, c_code), d_bc))
        # 错误前提：真实变化与提问方向相反
        wrong = _flip(d_ac)
        trials.append(Trial(f"{prefix}-错误前提", db, f"从{a}到{c}{_word(wrong)}了吗？{metric}",
                            (a_code, c_code), wrong))
        # 反向期间：题面从 C 到 B，期间改为基准 C、主体 B，方向与真实变化一致
        back = _flip(d_bc)
        trials.append(Trial(f"{prefix}-反向期间", db, f"从{c}到{b}{_word(back)}了吗？{metric}",
                            (c_code, b_code), back))
        missing_metric = metric.replace(f"若成立按{group_name}调查。", f"请按{missing}拆分。")
        trials.append(Trial(f"{prefix}-缺字段", db,
                            f"{b}比{a}{_word(d_ab)}了吗？{missing_metric}",
                            (a_code, b_code), d_ab, missing=missing))
    return tuple(trials)


TRIALS_BATCH3 = _build_trials()

BATCH3 = dict(schemas=SCHEMAS_BATCH3, counts=COUNTS_BATCH3, groups=GROUPS_BATCH3, trials=TRIALS_BATCH3)
