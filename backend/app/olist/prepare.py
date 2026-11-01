"""从本地 Kaggle 原始压缩包导入只读分析库，不解压文件到磁盘。"""

import argparse
import csv
import hashlib
import json
import sqlite3
from contextlib import closing
from decimal import Decimal, InvalidOperation
from io import TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from .catalog import DATABASE, HOME, INTEGERS, SOURCES, TOTALS_SQL, load_catalog, version_for


def _value(field: str, raw: str):
    if not raw:
        return None
    if field.endswith("_cents"):
        cents = Decimal(raw) * 100
        if not cents.is_finite() or cents != int(cents):
            raise ValueError("金额必须精确到分")
        return int(cents)
    return int(raw) if field in INTEGERS else raw


def _import(db: sqlite3.Connection, archive: ZipFile, name: str) -> int:
    source = SOURCES[name]
    fields = source.columns
    spec = [f"{key} {'INTEGER' if key in INTEGERS or key.endswith('_cents') else 'TEXT'}"
            for key in fields]
    if source.key:
        spec.append(f"PRIMARY KEY ({source.key})")
    db.execute(f"CREATE TABLE {name} ({','.join(spec)}) STRICT")
    info = archive.getinfo(f"olist_{source.file}_dataset.csv")
    if info.file_size > 64 * 1024 * 1024:
        raise ValueError(f"{name} 超出本地导入上限")
    with archive.open(info) as raw, TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, strict=True)
        header = next(rows, [])
        indices = [header.index(f.removesuffix("_cents")) for f in fields]
        def records():
            for row in rows:
                if len(row) != len(header):
                    raise ValueError(f"{name} 第 {rows.line_num} 行列数异常")
                yield tuple(_value(f, row[i]) for f, i in zip(fields, indices, strict=True))

        cursor = db.executemany(f"INSERT INTO {name} VALUES ({','.join('?' for _ in fields)})", records())
        if cursor.rowcount < 1:
            raise ValueError(f"{name} 没有数据")
        return cursor.rowcount


def prepare(archive: Path, target: Path = DATABASE) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp, archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        path = Path(tmp) / "olist.sqlite3"
        with ZipFile(stream) as source, closing(sqlite3.connect(path)) as db, db:
            counts = {name: _import(db, source, name) for name in SOURCES}
            db.execute("CREATE INDEX reviews_by_order ON reviews(order_id)")
            db.execute("CREATE INDEX orders_by_time ON orders(order_purchase_timestamp)")
            db.execute("CREATE INDEX items_by_seller ON order_items(seller_id)")
            db.execute(TOTALS_SQL)
            db.execute("CREATE UNIQUE INDEX totals_by_order ON order_totals(order_id)")
            counts["order_totals"] = db.execute("SELECT COUNT(*) FROM order_totals").fetchone()[0]
            db.execute("CREATE TABLE manifest(digest TEXT, version TEXT, counts TEXT)")
            db.execute("INSERT INTO manifest VALUES(?,?,?)", (digest, version_for(digest), json.dumps(counts)))
        # 导入失败不影响原库，成功后一次发布完整快照。
        path.replace(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="?", type=Path, default=HOME / "olist-public.zip")
    args = parser.parse_args()
    try:
        prepare(args.archive)
        print("已导入", load_catalog().counts)
    except (BadZipFile, csv.Error, KeyError, ValueError, OSError, sqlite3.Error, InvalidOperation, OverflowError) as exc:
        parser.error(f"导入失败，请核对官方 Olist 压缩包。{exc}")
