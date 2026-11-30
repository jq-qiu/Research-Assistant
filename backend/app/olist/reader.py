"""独立子进程只执行一次查询。库位置、表白名单和版本均由父进程提供。"""

import json
import math
from pathlib import Path
import re
import sqlite3
import sys
from contextlib import closing
from time import monotonic


FUNCTIONS = frozenset("""
    abs avg cast coalesce count date datetime dense_rank first_value floor ifnull iif instr
    julianday lag last_value lead length lower ltrim max min nullif rank replace round
    row_number rtrim strftime substr substring sum total trim typeof unixepoch upper
    like glob ntile percent_rank
""".split())

LIMITS = {
    sqlite3.SQLITE_LIMIT_ATTACHED: 0,
    sqlite3.SQLITE_LIMIT_COLUMN: 64,
    sqlite3.SQLITE_LIMIT_LENGTH: 65536,
    sqlite3.SQLITE_LIMIT_SQL_LENGTH: 16000,
    sqlite3.SQLITE_LIMIT_EXPR_DEPTH: 48,
    sqlite3.SQLITE_LIMIT_COMPOUND_SELECT: 8,
    sqlite3.SQLITE_LIMIT_VDBE_OP: 20000,
    sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER: 0,
    sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH: 128,
}


def query(path: str, version: str, tables: list[str], sql: str) -> dict:
    if not re.match(r"\s*(SELECT|WITH)\b", sql, re.I):
        raise ValueError("只接受一条以 SELECT 或 WITH 开头的查询")
    used = set()

    def authorize(action, first, second, dbname, source):
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and first in tables and dbname in {"main", "temp", None}:
            used.add(first)
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and second.lower() in FUNCTIONS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    deadline = monotonic() + 5
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA hard_heap_limit=134217728")
        db.execute("PRAGMA cache_size=-32768")
        db.execute("BEGIN")
        if db.execute("SELECT version FROM manifest").fetchone() != (version,):
            raise ValueError("数据版本已变化，请重新开始分析")
        # USING 关联可能不触发对键列的单独授权。展开白名单视图时记录两侧来源。
        for table in tables:
            db.execute(f'CREATE TEMP VIEW "{table}" AS SELECT * FROM main."{table}"')
        db.execute("PRAGMA query_only=ON")
        for category, limit in LIMITS.items():
            db.setlimit(category, limit)
        db.set_authorizer(authorize)
        db.set_progress_handler(lambda: monotonic() > deadline, 10000)
        cursor = db.execute(sql)
        if not used or cursor.description is None:
            raise ValueError("查询必须读取业务表")
        columns = [column[0] for column in cursor.description]
        if len(columns) > 12 or len(set(columns)) != len(columns) or any(
            not c.strip() or len(c) > 64 or not c.isprintable() for c in columns
        ):
            raise ValueError("请为每列指定简短且不重复的别名，最多 12 列")
        rows = cursor.fetchmany(31)
        if len(rows) > 30:
            raise ValueError("结果超过 30 行，请聚合或限定排名范围，未返回截断数据")
        for row in rows:
            for v in row:
                if (isinstance(v, bytes) or isinstance(v, float) and not math.isfinite(v)
                        or isinstance(v, str) and (len(v) > 160 or not v.isprintable())):
                    raise ValueError("结果含二进制、非有限数值或过长文本，请改用简短的汇总值")
        return {"tables": sorted(used), "columns": columns, "rows": rows}


if __name__ == "__main__":
    try:
        result = query(**json.load(sys.stdin))
    except sqlite3.Error as exc:
        detail = str(exc)
        if detail == "interrupted":
            detail = "查询超出时间上限，请缩小范围或先按关联键汇总"
        # 只公开有助于修正问题的诊断，不返回文件系统信息。
        if not detail.startswith(("查询超出", "no such column", "no such table", "ambiguous column", "near ",
                                  "misuse of", "no such function", "wrong number of arguments")):
            detail = "请检查表名、函数、查询规模与只读限制"
        result = {"error": "SQL 执行失败，" + detail[:160]}
    except ValueError as exc:
        result = {"error": str(exc)[:160]}
    print(json.dumps(result, allow_nan=False))
