"""从数据库实测低基数分组字段，作为可检验维度的候选。

维度可用性不再只写在提示词或业务常量里：程序直接读快照，沿共享键找出
能与分母主表关联的表，列出基数适中、能作为分组维度的字段交给规划器。
"""

from collections import deque
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
import sqlite3

from .catalog import Catalog


MAX_DISTINCT = 100


@dataclass(frozen=True)
class Candidate:
    table: str
    column: str
    distinct: int
    join: str  # 该字段所在表如何关联回分母表

    def describe(self) -> dict:
        return {"column": self.column, "table": self.table, "distinct": self.distinct, "join": self.join}


def _unquote(name: str) -> str:
    name = name.strip()
    if len(name) >= 2 and name[0] == name[-1] and name[0] in "\"`[]":
        return name[1:-1]
    return name


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _base(population) -> tuple[str, str, str]:
    """从分母定义里取出主表名、主键列和月份列。"""
    source = population.source.split()[0]
    table = _unquote(source.split(".")[-1])
    entity = _unquote(population.entity.split(".")[-1])
    month = _unquote(population.month.split(".")[-1])
    return table, entity, month


def _graph(db, tables: list[str], columns: dict[str, list[str]]) -> dict[str, list[tuple[str, str, str]]]:
    """共享键边：两表同名，且至少一侧该列唯一（多为对方主键），才视为可安全关联。"""
    counts: dict[tuple[str, str], tuple[int, int]] = {}
    for table in tables:
        total = db.execute(f"SELECT COUNT(*) FROM {_quoted(table)}").fetchone()[0]
        for column in columns[table]:
            distinct = db.execute(
                f"SELECT COUNT(DISTINCT {_quoted(column)}) FROM {_quoted(table)}").fetchone()[0]
            counts[(table, column)] = (distinct, total)
    edges: dict[str, list[tuple[str, str, str]]] = {table: [] for table in tables}
    for i, left in enumerate(tables):
        for right in tables[i + 1:]:
            shared = [c for c in columns[left] if c in columns[right]]
            unique = [c for c in shared
                      if counts[(left, c)][0] == counts[(left, c)][1]
                      or counts[(right, c)][0] == counts[(right, c)][1]]
            if not unique:
                continue
            key = "、" .join(unique)
            edges[left].append((right, key, unique[0]))
            edges[right].append((left, key, unique[0]))
    return edges


def _scan(path: str, base_table: str, entity: str, month: str) -> tuple[Candidate, ...]:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        tables = sorted(row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name<>'manifest'"))
        if base_table not in tables:
            return ()
        columns: dict[str, list[str]] = {}
        keys: dict[str, set[str]] = {}
        for table in tables:
            info = db.execute(f"PRAGMA table_info({_quoted(table)})").fetchall()
            columns[table] = [row[1] for row in info]
            keys[table] = {row[1] for row in info if row[5]}
        pk_any = {column for table in tables for column in keys[table]}
        edges = _graph(db, tables, columns)
        # 沿共享键从分母表向外找，最多两跳，记录路径与深度。
        reached: dict[str, tuple[int, str]] = {base_table: (0, "")}
        queue = deque([base_table])
        while queue:
            table = queue.popleft()
            depth, path = reached[table]
            if depth == 2:
                continue
            for neighbor, key, _ in edges[table]:
                if neighbor in reached:
                    continue
                reached[neighbor] = (depth + 1, f"{path}→{neighbor}" if path else neighbor)
                queue.append(neighbor)
        found: list[Candidate] = []
        for table, (depth, route) in reached.items():
            total = db.execute(f"SELECT COUNT(*) FROM {_quoted(table)}").fetchone()[0]
            for column in columns[table]:
                if column == entity or column == month:
                    continue
                if column.lower() == "month" or column.lower().endswith("_month"):
                    continue
                # 任何表的主键列都是对象身份，不能当分组维度。
                if column in keys[table] or column in pk_any or column.lower().endswith("_id"):
                    continue
                distinct = db.execute(
                    f"SELECT COUNT(DISTINCT {_quoted(column)}) FROM {_quoted(table)}").fetchone()[0]
                if not 2 <= distinct <= MAX_DISTINCT:
                    continue
                found.append(Candidate(table, column, distinct, route))
    found.sort(key=lambda item: (item.table != base_table, item.table, item.column))
    return tuple(found)


@lru_cache(maxsize=16)
def _cached(path: str, base_table: str, entity: str, month: str) -> tuple[Candidate, ...]:
    try:
        return _scan(path, base_table, entity, month)
    except sqlite3.Error:
        return ()


def candidates(catalog: Catalog) -> tuple[Candidate, ...]:
    """返回该快照里可检验的低基数分组字段；没有可用分母时为空。"""
    if not catalog.populations:
        return ()
    population = catalog.populations.get("all") or next(iter(catalog.populations.values()))
    base_table, entity, month = _base(population)
    return _cached(str(catalog.path), base_table, entity, month)


def describe(catalog: Catalog) -> list[dict]:
    return [item.describe() for item in candidates(catalog)]
