"""从数据库实测低基数分组字段，作为可检验维度的候选。

维度可用性不再只写在提示词或业务常量里：程序直接读快照，沿共享键找出
能与分母主表关联的表，列出基数适中、能作为分组维度的字段交给规划器；
同时标出哪些维度可以事后直接按它分组（沿关联路径每个分母对象至多一行，不放大样本）。
"""

from collections import deque
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
import sqlite3

from .catalog import Catalog


MAX_DISTINCT = 100


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True)
class Candidate:
    table: str
    column: str
    distinct: int
    join: str  # 该字段所在表如何关联回分母表（展示用）
    # 事后按该维度分组所需的连接路径：每步 (子表, 子表连接列, 父表连接列)。
    hops: tuple = ()
    groupable: bool = False
    # 路径会放大样本（一对多）时不能直接分组，但可先按实体聚合取代表值再 join。
    aggregate: bool = False
    # 少量真实取值，帮规划器把题面用词（如「窗口」）对到实际字段（东窗 / 西窗）。
    values: tuple = ()

    def describe(self) -> dict:
        result = {"column": self.column, "table": self.table, "distinct": self.distinct, "join": self.join}
        if self.groupable:
            result["groupable"] = True
        elif self.aggregate:
            result["aggregate"] = True
        if self.values:
            result["values"] = list(self.values)
        return result

    def joins_sql(self, base_table: str, base_alias: str | None = None) -> str:
        """生成 INNER JOIN 片段，接在分母主表（表名 base_table，可能带别名 base_alias）之后。"""
        clauses = []
        for child, child_key, parent, parent_key in self.hops:
            parent_ref = base_alias if parent == base_table and base_alias else quoted(parent)
            clauses.append(f"JOIN {quoted(child)} ON {quoted(child)}.{quoted(child_key)}="
                           f"{parent_ref}.{quoted(parent_key)}")
        return " ".join(clauses)

    def value_sql(self) -> str:
        """分组表达式（表名直接限定，无需别名）。"""
        return f"{quoted(self.table)}.{quoted(self.column)}"

    def aggregate_sql(self, base_table: str, entity: str, base_alias: str | None = None) -> str:
        """fan-out 路径的聚合子查询：每个实体一行，取该实体的代表值（MAX），不放大样本。"""
        from_base = f"{quoted(base_table)} {base_alias}" if base_alias else quoted(base_table)
        joins = self.joins_sql(base_table, base_alias)
        qual = f"{base_alias}." if base_alias else f"{quoted(base_table)}."
        return (f"(SELECT {qual}{quoted(entity)} AS entity, MAX({self.value_sql()}) AS label "
                f"FROM {from_base} {joins} GROUP BY {qual}{quoted(entity)})")


def unquote(name: str) -> str:
    name = name.strip()
    if len(name) >= 2 and name[0] == name[-1] and name[0] in "\"`[]":
        return name[1:-1]
    return name


def _base(population) -> tuple[str, str, str]:
    """从分母定义里取出主表名、主键列和月份列。"""
    source = population.source.split()[0]
    table = unquote(source.split(".")[-1])
    entity = unquote(population.entity.split(".")[-1])
    month = unquote(population.month.split(".")[-1])
    return table, entity, month


def _graph(tables: list[str], columns: dict[str, list[str]],
           counts: dict[tuple[str, str], tuple[int, int]]):
    """共享键边：两表存在同名键列，且至少一侧在该列上唯一时才可安全关联。

    counts[(table, column)] = (distinct, total)，由 _scan 的单次统计扫一遍得到。
    返回 edges[table] = [(neighbor, key, no_fanout)]：从 table 连到 neighbor 不放大，
    当且仅当 neighbor 在该共享键上唯一（每行至多匹配一条）。
    """
    edges: dict[str, list[tuple[str, str, bool]]] = {table: [] for table in tables}
    for i, left in enumerate(tables):
        for right in tables[i + 1:]:
            shared = [c for c in columns[left]
                      if c in columns[right]
                      and (counts[(left, c)][0] == counts[(left, c)][1]
                           or counts[(right, c)][0] == counts[(right, c)][1])]
            if not shared:
                continue
            # 多个共享列时优先取两侧都唯一的列，避免把非唯一列当键而误判 no_fanout。
            key = next((c for c in shared
                        if counts[(left, c)][0] == counts[(left, c)][1] == counts[(right, c)][0]
                        == counts[(right, c)][1]), shared[0])
            left_unique = counts[(left, key)][0] == counts[(left, key)][1]
            right_unique = counts[(right, key)][0] == counts[(right, key)][1]
            edges[left].append((right, key, right_unique))
            edges[right].append((left, key, left_unique))
    return edges


def _samples(db: sqlite3.Connection, table: str, column: str, limit: int = 3) -> tuple:
    """取少量真实取值供规划器对齐用词；值太长或为空则跳过，避免把长文本塞进提示。"""
    try:
        rows = db.execute(
            f"SELECT DISTINCT CAST({quoted(column)} AS TEXT) FROM {quoted(table)} "
            f"WHERE {quoted(column)} IS NOT NULL ORDER BY 1 LIMIT ?", (limit,)).fetchall()
    except sqlite3.Error:
        return ()
    values = []
    for (value,) in rows:
        text = " ".join(str(value).split())
        if text and len(text) <= 24:
            values.append(text)
    return tuple(values)


def _scan(path: str, base_table: str, entity: str, month: str) -> tuple[Candidate, ...]:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        tables = sorted(row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name<>'manifest'"))
        if base_table not in tables:
            return ()
        columns: dict[str, list[str]] = {}
        keys: dict[str, set[str]] = {}
        numeric: set[tuple[str, str]] = set()
        for table in tables:
            info = db.execute(f"PRAGMA table_info({quoted(table)})").fetchall()
            columns[table] = [row[1] for row in info]
            keys[table] = {row[1] for row in info if row[5]}
            # 数值列是度量不是分组维度（如等待分钟、返工标记），不能作为候选分组。
            numeric |= {(table, row[1]) for row in info
                        if any(kind in (row[2] or "").upper() for kind in ("INT", "REAL", "NUM", "FLOA", "DOUB"))}
        pk_any = {column for table in tables for column in keys[table]}
        # 每表每列只统计一次 (distinct, total)，图构建与候选筛选共用，避免两遍 COUNT(DISTINCT)。
        counts: dict[tuple[str, str], tuple[int, int]] = {}
        for table in tables:
            total = db.execute(f"SELECT COUNT(*) FROM {quoted(table)}").fetchone()[0]
            for column in columns[table]:
                distinct = db.execute(
                    f"SELECT COUNT(DISTINCT {quoted(column)}) FROM {quoted(table)}").fetchone()[0]
                counts[(table, column)] = (distinct, total)
        edges = _graph(tables, columns, counts)
        # 沿共享键从分母表向外找，最多两跳；记录是否全程无放大与连接路径。
        reached: dict[str, tuple[int, bool, str, tuple]] = {base_table: (0, True, "", ())}
        queue = deque([base_table])
        while queue:
            table = queue.popleft()
            depth, safe, route, hops = reached[table]
            if depth == 2:
                continue
            for neighbor, key, no_fanout in edges[table]:
                if neighbor in reached:
                    continue
                step = (neighbor, key, table, key)
                reached[neighbor] = (depth + 1, safe and no_fanout,
                                     f"{route}→{neighbor}" if route else neighbor, hops + (step,))
                queue.append(neighbor)
        found: list[Candidate] = []
        for table, (_depth, safe, route, hops) in reached.items():
            for column in columns[table]:
                if column == entity or column == month:
                    continue
                if column.lower() == "month" or column.lower().endswith("_month"):
                    continue
                # 任何表的主键列都是对象身份，不能当分组维度。
                if column in keys[table] or column in pk_any or column.lower().endswith("_id"):
                    continue
                if (table, column) in numeric:
                    continue
                distinct = counts[(table, column)][0]
                if not 2 <= distinct <= MAX_DISTINCT:
                    continue
                found.append(Candidate(table, column, distinct, route, hops=hops,
                                       groupable=bool(safe), aggregate=not safe,
                                       values=_samples(db, table, column)))
    found.sort(key=lambda item: (item.table != base_table, item.table, item.column))
    return tuple(found)


@lru_cache(maxsize=16)
def _cached(path: str, version: str, base_table: str, entity: str, month: str) -> tuple[Candidate, ...]:
    try:
        return _scan(path, base_table, entity, month)
    except sqlite3.Error:
        return ()


def candidates(catalog: Catalog) -> tuple[Candidate, ...]:
    """返回该快照里可检验的低基数分组字段；没有可用分母时为空。

    缓存键包含 catalog.version：prepare() 是原子替换同一路径文件，只按路径会命中旧 schema。
    """
    if not catalog.populations:
        return ()
    population = catalog.populations.get("all") or next(iter(catalog.populations.values()))
    base_table, entity, month = _base(population)
    return _cached(str(catalog.path), str(catalog.version), base_table, entity, month)


def describe(catalog: Catalog) -> list[dict]:
    return [item.describe() for item in candidates(catalog)]
