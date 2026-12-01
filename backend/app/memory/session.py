"""按会话名保存成功问答，数据版本变化或并发追问冲突时拒绝混用历史。"""

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path


class SessionError(Exception):
    """可在运行事件中展示的会话错误。"""


@dataclass(frozen=True)
class Session:
    name: str
    version: str
    path: Path

    def __post_init__(self):
        if not re.fullmatch(r"[\w.-]{1,64}", self.name):
            raise ValueError("会话名限 1 至 64 个字母、汉字、数字、下划线、点或短横线")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # 建表检查独立提交，避免两个进程同时从读事务升级写锁。
            with closing(sqlite3.connect(self.path, autocommit=True)) as db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS exchanges (
                        session TEXT NOT NULL, revision INTEGER NOT NULL,
                        dataset_version TEXT NOT NULL, run_id TEXT NOT NULL UNIQUE,
                        question TEXT NOT NULL, answer TEXT NOT NULL,
                        PRIMARY KEY (session, revision)
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS working_memory (
                        run_id TEXT PRIMARY KEY REFERENCES exchanges(run_id) ON DELETE CASCADE,
                        content TEXT NOT NULL
                    )
                """)
                yield db
        except sqlite3.IntegrityError:
            raise SessionError("该会话已有新回答，请重新提交问题以使用最新上下文。") from None
        except (OSError, sqlite3.Error):
            raise SessionError("无法读写本地会话库，请检查目录权限、磁盘和文件占用。") from None

    def load(self, limit: int) -> tuple[int, list[tuple[str, str]]]:
        """只取近期完整问答，返回已提交的版本号和从新到旧的记录。"""
        revision, pairs, _ = self.read(limit)
        return revision, pairs

    def read(self, limit: int) -> tuple[int, list[tuple[str, str]], dict]:
        """同一快照只继承最新成功问答的状态，切换话题后不得回溯更旧的任务。"""
        with self._connect() as db:
            rows = db.execute("""
                SELECT revision, dataset_version, question, answer, content
                FROM exchanges LEFT JOIN working_memory USING(run_id)
                WHERE session = ? ORDER BY revision DESC LIMIT ?
            """, (self.name, limit)).fetchall()
        if any(row[1] != self.version for row in rows):
            raise SessionError("本次数据与会话数据不一致，请使用原文件或更换 --session 名称。")
        if not rows:
            return 0, [], {}
        try:
            memory = json.loads(rows[0][4]) if rows[0][4] is not None else {}
            if not isinstance(memory, dict):
                raise ValueError
        except ValueError:
            raise SessionError("会话中的调查范围损坏，请更换会话。") from None
        return rows[0][0], [(r[2], r[3]) for r in rows], memory

    def recall(self, mode: str, revision: int) -> dict:
        """仅按显式请求找回同一会话与快照上的调查条件，不取旧报告或结论。"""
        with self._connect() as db:
            row = db.execute("""
                SELECT json_extract(content, '$.goal')
                FROM exchanges JOIN working_memory USING(run_id)
                WHERE session = ? AND dataset_version = ? AND revision <= ?
                  AND json_extract(content, '$.goal.mode') = ?
                ORDER BY revision DESC LIMIT 1
            """, (self.name, self.version, revision, mode)).fetchone()
        return {"goal": json.loads(row[0])} if row else {}

    def append(self, revision: int, run_id: str, question: str, answer: str, memory: dict | None = None) -> None:
        # 用读历史时的版本号竞争下一条记录，模型请求期间不占用数据库锁。
        values = (self.name, revision + 1, self.version, run_id, question, answer)
        content = json.dumps(memory, sort_keys=True, ensure_ascii=False, allow_nan=False) if memory else None
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            inserted = db.execute("""
                INSERT INTO exchanges (session, revision, dataset_version, run_id, question, answer)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO NOTHING
            """, values)
            if inserted.rowcount == 0:
                previous = db.execute("""
                    SELECT session, revision, dataset_version, run_id, question, answer, content
                    FROM exchanges LEFT JOIN working_memory USING(run_id) WHERE run_id = ?
                """, (run_id,)).fetchone()
                if previous != (*values, content):
                    raise SessionError("同一次运行已提交不同的问答、范围或版本，拒绝重复写入。")
            elif content:
                db.execute("INSERT INTO working_memory VALUES (?, ?)", (run_id, content))
            db.execute("COMMIT")
