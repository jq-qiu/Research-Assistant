"""小型 CSV 存在工作台的本机数据库中，文件名只用于展示。"""

import csv
import sqlite3
from urllib.parse import unquote
from uuid import uuid4

from fastapi import HTTPException, Request

from app.tools.tabular import MAX_CSV_BYTES, Table, parse_csv

from .runs import Conflict


def describe(table: Table) -> dict:
    profile = table.profile()
    return {
        "columns": table.columns, "count": profile["rows"], "profile": profile["columns"],
        "rows": [[row[key] for key in table.columns] for row in table.rows[:6]],
    }


async def read_upload(request: Request) -> tuple[str, bytes]:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "text/csv":
        raise HTTPException(415, "仅接受 CSV 文件")
    try:
        name = unquote(request.headers.get("x-file-name", ""), errors="strict").strip()
    except UnicodeDecodeError:
        raise HTTPException(422, "无法解析文件名") from None
    if (not 5 <= len(name) <= 128 or not name.lower().endswith(".csv")
            or not name.isprintable() or any(c in name for c in "/\\:")):
        raise HTTPException(422, "请提供不含路径的 CSV 文件名，最长 128 个字符")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_CSV_BYTES:
            raise HTTPException(413, "文件过大，请上传不超过 1 MiB 的 CSV")
        raw.extend(chunk)
    return name, bytes(raw)


class Uploads:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS uploads (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, content BLOB NOT NULL
                )
            """)

    @staticmethod
    def info(key: str, name: str) -> dict:
        return {"id": key, "file": name, "name": name, "uploaded": True, "question": ""}

    def recent(self) -> list[dict]:
        return [self.info(*row) for row in self.db.execute("SELECT id, name FROM uploads ORDER BY rowid DESC")]

    def save(self, name: str, raw: bytes) -> dict:
        try:
            table = parse_csv(raw)
        except UnicodeDecodeError:
            raise HTTPException(422, "请将 CSV 另存为 UTF-8 编码再上传") from None
        except csv.Error:
            raise HTTPException(422, "无法解析 CSV，请检查引号、分隔符或单元格长度") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        key = uuid4().hex
        with self.db:
            self.db.execute("INSERT INTO uploads VALUES (?,?,?)", (key, name, raw))
        return self.info(key, name) | describe(table)

    def load(self, key: str) -> tuple[str, Table]:
        row = self.db.execute("SELECT name, content FROM uploads WHERE id=?", (key,)).fetchone()
        if row is None:
            raise HTTPException(404, "数据表不存在或已移除")
        return row["name"], parse_csv(row["content"])

    def remove(self, key: str) -> None:
        with self.db:
            if self.db.execute("SELECT 1 FROM runs WHERE dataset=? AND status='running'", (key,)).fetchone():
                raise Conflict("该表仍在分析中，请等待完成或先停止任务。")
            if not self.db.execute("DELETE FROM uploads WHERE id=?", (key,)).rowcount:
                raise HTTPException(404, "上传的数据表不存在")
