"""Olist 语义层。统一统计粒度、指标定义、数据来源、允许的分组与候选因素。"""

from dataclasses import dataclass
import json
from pathlib import Path


@dataclass(frozen=True)
class Metric:
    name: str
    definition: str
    samples: str
    complete: str = "1"


BASKET = """CASE WHEN t.items=1 THEN '单件' WHEN t.items>1 THEN '多件' ELSE '件数未知' END"""


def cohort(condition: str) -> str:
    # 先在全部签收记录中找到每个买家的首单，再筛首购月份。并列首单按订单号选归属。
    return f"""WITH history AS (
        SELECT c.customer_unique_id AS buyer, o.order_id, c.customer_state, o.order_purchase_timestamp AS ts,
               FIRST_VALUE(o.order_purchase_timestamp) OVER w AS first_ts, ROW_NUMBER() OVER w AS seq
        FROM orders o JOIN customers c USING(customer_id) WHERE o.order_status='delivered'
        WINDOW w AS (PARTITION BY c.customer_unique_id ORDER BY o.order_purchase_timestamp,o.order_id)
    ), buyers AS (
        SELECT buyer, substr(first_ts,1,7) AS m,
               MAX(CASE WHEN seq=1 THEN customer_state END) AS region,
               MAX(CASE WHEN seq=1 THEN order_id END) AS first_order,
               MAX({condition}) AS hit
        FROM history WHERE substr(first_ts,1,7) IN (SELECT month FROM periods)
        GROUP BY buyer, substr(first_ts,1,7))
    SELECT m, COALESCE(region,'未知州') AS regions, {BASKET} AS basket, hit
    FROM buyers LEFT JOIN order_totals t ON t.order_id=first_order"""


CUTOFF = "(SELECT date(MAX(order_purchase_timestamp)) FROM orders WHERE order_status='delivered')"


SEMANTICS_FILE = Path(__file__).resolve().with_name("semantics.json")
_SQL_DATA = json.loads(SEMANTICS_FILE.read_text(encoding="utf-8"))
_BASKET = _SQL_DATA["sql"]["basket"]
_CUTOFF = _SQL_DATA["sql"]["cutoff"]


def _metric_from_json(code: str, days: int | None = None) -> Metric:
    item = _SQL_DATA["ratios"][code]
    if "samples" in item:
        return Metric(item["name"], item["definition"],
                      item["samples"].format(basket=_BASKET))
    days = days or item.get("default_days", 90)
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("复购窗口须为 1 至 365 天")
    name = f"{days} 天复购率" if code == "repurchase" else item["name"]
    condition = item["condition"].format(days=days)
    return Metric(name, item["definition"].format(days=days),
                  cohort(condition),
                  item["complete"].format(days=days, cutoff=_CUTOFF) if code == "repurchase"
                  else item["complete"].format(cutoff=_CUTOFF))


RATIOS = {
    "bad_review": _metric_from_json("bad_review"),
    "retention": _metric_from_json("retention"),
    "repurchase": _metric_from_json("repurchase", 90),
    "late": _metric_from_json("late"),
}


def repurchase(days: int) -> Metric:
    return _metric_from_json("repurchase", days)


def metric_for(scope: dict) -> Metric:
    if scope["mode"] == "repurchase":
        return repurchase(scope.get("days") or 90)
    return RATIOS[scope["mode"]]


@dataclass(frozen=True)
class Dimension:
    name: str
    aliases: tuple[str, ...]
    effects: tuple[str, str] | None = None


@dataclass(frozen=True)
class Measure:
    name: str
    grain: str
    source: str
    dimensions: tuple[str, ...]
    description: str
    ratio: bool = True
    window: bool = False

    @property
    def factors(self) -> tuple[str, ...]:
        if not self.ratio:
            return ("volume", "order_value")
        return tuple(f"{axis}_{suffix}" for axis in self.dimensions for suffix in ("mix", "within"))


def load_semantics(path: Path = SEMANTICS_FILE) -> tuple[dict[str, Dimension], dict[str, Measure], dict[str, str]]:
    """从数据文件加载维度、因子与指标声明，程序只做结构校验。

    指标定义不再写死在 Python 里：换业务/改口径改 JSON 即可，加载时校验结构不变量。
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    dims: dict[str, Dimension] = {}
    for key, item in data["dimensions"].items():
        effects = item.get("effects")
        dims[key] = Dimension(item["name"], tuple(item.get("aliases", ())),
                              tuple(effects) if effects else None)
    factors = dict(data["factors"])
    for key, dim in dims.items():
        if dim.effects:
            mix, within = dim.effects
            factors.setdefault(f"{key}_mix", mix)
            factors.setdefault(f"{key}_within", within)
    measures: dict[str, Measure] = {}
    for code, item in data["measures"].items():
        dimensions = tuple(item["dimensions"])
        if not set(dimensions) <= set(dims):
            raise ValueError(f"指标 {code} 引用了未声明的维度：{set(dimensions) - set(dims)}")
        ratio = bool(item.get("ratio", True))
        if ratio and not all(dims[d].effects for d in dimensions):
            raise ValueError(f"比率指标 {code} 的维度必须声明 effects")
        if code in RATIOS and RATIOS[code].name != item["name"] and not item["name"].startswith("复购"):
            # repurchase 的展示名含观察天数（"N 天复购率"），其余与计算 SQL 的登记名一致。
            raise ValueError(f"指标 {code} 的名称与计算 SQL 的登记名不一致")
        measures[code] = Measure(item["name"], item["grain"], item["source"], dimensions,
                                 item["description"], ratio=ratio, window=bool(item.get("window", False)))
    if set(measures) != set(data["measures"]):
        raise ValueError("指标声明不完整")
    return dims, measures, factors


DIMENSIONS, MEASURES, FACTORS = load_semantics()
AXES = {alias: key for key, dim in DIMENSIONS.items() for alias in (dim.name, *dim.aliases)}
RATIO_AXES = tuple(key for key, dim in DIMENSIONS.items() if dim.effects)


def glossary() -> str:
    metrics = [f"{code} {m.name}（按{m.grain}）{m.description}" for code, m in MEASURES.items()]
    axes = "、".join(f"{a} {d.name}" for a, d in DIMENSIONS.items())
    tests = "、".join(f"{code} {name}" for code, name in FACTORS.items())
    return "\n".join([*metrics, "可选维度 " + axes, "可验证的因素 " + tests])
