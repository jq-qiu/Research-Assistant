"""统一维护源列、表粒度和可供模型查询的字段。"""

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from sqlglot import exp, parse_one

from .population import ORDER_POPULATIONS, Population


HOME = Path(__file__).resolve().parents[3] / ".insightagent"
DATABASE = HOME / "olist.sqlite3"


@dataclass(frozen=True)
class Source:
    file: str
    grain: str
    fields: str
    key: str
    many_per_order: bool = False

    @property
    def columns(self) -> list[str]:
        return self.fields.split()


SOURCES = {
    "orders": Source("orders", "每单一行，customer_id 关联 customers，签收状态 delivered",
                     "order_id customer_id order_status order_purchase_timestamp "
                     "order_delivered_customer_date order_estimated_delivery_date", "order_id"),
    "order_items": Source("order_items", "每单多件，按 product_id 和 seller_id 关联商品及卖家",
                          "order_id order_item_id product_id seller_id price_cents freight_value_cents",
                          "order_id,order_item_id", many_per_order=True),
    "payments": Source("order_payments", "每单可分多笔。payment_installments 是期数，原表存在 0，"
                       "不能将 0 归入 1 期或多期（>1）",
                       "order_id payment_sequential payment_type payment_installments payment_value_cents",
                       "order_id,payment_sequential", many_per_order=True),
    "reviews": Source("order_reviews", "每条评价一行，同一订单可能有多条评价",
                      "order_id review_id review_score review_answer_timestamp", "", many_per_order=True),
    "customers": Source("customers", "每个 customer_id 一行，跨订单识别同一买家用 customer_unique_id",
                        "customer_id customer_unique_id customer_state", "customer_id"),
    "products": Source("products", "每种商品一行，类别为葡萄牙语，可能为空",
                       "product_id product_category_name", "product_id"),
    "sellers": Source("sellers", "每个卖家一行", "seller_id seller_state", "seller_id"),
}

@dataclass(frozen=True)
class Amount:
    name: str
    table: str
    detail: str
    total: str


GOODS = Amount("商品额（不含运费）", "order_items", "price_cents", "goods_cents")
FREIGHT = Amount("运费", "order_items", "freight_value_cents", "freight_cents")
PAID = Amount("支付额", "payments", "payment_value_cents", "paid_cents")
AMOUNTS = (GOODS, FREIGHT, PAID)
# audit 登记原始明细表，用于独立逐单复算：与查询读取的 order_totals 不是同一份数据。
OLIST_MEASUREMENTS = {
    key: dict(label=label, table="order_totals", column=amount.total, entity="order_id",
              unit="分（雷亚尔）", terms=terms,
              audit=dict(table=amount.table, entity="order_id", column=amount.detail))
    for key, label, amount, terms in (
        ("goods", "每单商品额", GOODS, ("商品额", "商品金额")),
        ("paid", "每单支付额", PAID, ("支付额", "支付金额")),
        ("freight", "每单运费", FREIGHT, ("运费",)),
    )
}


def amount_rules() -> str:
    definitions = "。".join(f"{a.name}按 {a.table}.{a.detail} 汇总为 {a.total}" for a in AMOUNTS)
    details = "、".join(name for name, source in SOURCES.items() if source.many_per_order)
    return (f"金额以分存储。{definitions}。整单金额从 order_totals 读取，按订单号关联。"
            f"{details} 每单可有多行。先分别按 order_id 汇总再关联，不能按金额去重。")


# 两侧分别按订单汇总，再关联。没有明细的订单保留空值，不能当作零金额。
TOTALS_SQL = f"""
CREATE TABLE order_totals AS
WITH i AS (
    SELECT order_id, COUNT(*) AS items, SUM({GOODS.detail}) AS {GOODS.total},
           SUM({FREIGHT.detail}) AS {FREIGHT.total} FROM {GOODS.table} GROUP BY order_id
), p AS (
    SELECT order_id, COUNT(*) AS payments, SUM({PAID.detail}) AS {PAID.total}
    FROM {PAID.table} GROUP BY order_id
)
SELECT o.order_id, i.items, i.{GOODS.total}, i.{FREIGHT.total}, p.payments, p.{PAID.total}
FROM orders o LEFT JOIN i USING(order_id) LEFT JOIN p USING(order_id)
"""
TOTALS = Source("", "每单一行，明细和支付各自预聚合，缺失为 NULL，商品额不含运费",
                "order_id items goods_cents freight_cents payments paid_cents", "order_id")
TABLES = {**SOURCES, "order_totals": TOTALS}
INTEGERS = {"order_item_id", "payment_sequential", "payment_installments", "review_score"}


def version_for(digest: str) -> str:
    spec = [(name, table.fields, table.key) for name, table in TABLES.items()]
    return hashlib.sha256((digest + json.dumps(spec) + TOTALS_SQL).encode()).hexdigest()


@dataclass(frozen=True)
class Catalog:
    path: Path
    version: str
    counts: dict[str, int]
    populations: dict[str, Population] = field(default_factory=dict, kw_only=True)
    measurements: dict[str, dict] = field(default_factory=dict, kw_only=True)
    official_olist: bool = field(default=False, kw_only=True)

    def column_names(self) -> dict[str, set[str]]:
        """统一读取显式列清单和 SQLite 表定义，包括聚合建表后未标注类型的列。"""
        result = {}
        for name, info in self.describe().items():
            if "ddl" in info:
                schema = parse_one(info["ddl"], read="sqlite").this
                result[name] = {c.name.lower() for c in schema.expressions
                                if isinstance(c, (exp.ColumnDef, exp.Identifier))}
            else:
                result[name] = {column.lower() for column in info["columns"]}
        return result

    def describe(self) -> dict:
        return {name: {"rows": self.counts[name], "grain": table.grain, "key": table.key,
                       "columns": table.columns,
                       "measurements": [m for m in self.measurements.values() if m["table"] == name]}
                for name, table in TABLES.items()}


def load_catalog(path: Path = DATABASE) -> Catalog:
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            digest, version, counts = db.execute("SELECT digest, version, counts FROM manifest").fetchone()
            counts = json.loads(counts)
            if version != version_for(digest) or counts.keys() != TABLES.keys():
                raise ValueError
            return Catalog(path, version, counts, populations=ORDER_POPULATIONS,
                           measurements=OLIST_MEASUREMENTS, official_olist=True)
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        raise ValueError("Olist 数据未就绪，请运行 python -m app.olist.prepare 导入公开数据。") from None
