"""按会话名保存成功问答，数据版本变化或并发追问冲突时拒绝混用历史。"""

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
            # 建表检查独立提交，避免两个进程同时从读事务升级写锁。每次追加仅有一条原子写入。
            with closing(sqlite3.connect(self.path, autocommit=True)) as db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS exchanges (
                        session TEXT NOT NULL, revision INTEGER NOT NULL,
                        dataset_version TEXT NOT NULL, run_id TEXT NOT NULL UNIQUE,
                        question TEXT NOT NULL, answer TEXT NOT NULL,
                        PRIMARY KEY (session, revision)
                    )
                """)
                yield db
        except sqlite3.IntegrityError:
            raise SessionError("该会话已有新回答，请重新提交问题以使用最新上下文。") from None
        except (OSError, sqlite3.Error):
            raise SessionError("无法读写本地会话库，请检查目录权限、磁盘和文件占用。") from None

    def load(self, limit: int) -> tuple[int, list[tuple[str, str]]]:
        """只取近期完整问答，返回已提交的版本号和从新到旧的记录。"""
        with self._connect() as db:
            rows = db.execute("""
                SELECT revision, dataset_version, question, answer
                FROM exchanges WHERE session = ? ORDER BY revision DESC LIMIT ?
            """, (self.name, limit)).fetchall()
        if any(version != self.version for _, version, _, _ in rows):
            raise SessionError("本次 CSV 内容与会话数据不一致，请使用原文件或更换 --session 名称。")
        return (rows[0][0] if rows else 0), [(q, a) for _, _, q, a in rows]

    def append(self, revision: int, run_id: str, question: str, answer: str) -> None:
        # 用读历史时的版本号竞争下一条记录，模型请求期间不占用数据库锁。
        values = (self.name, revision + 1, self.version, run_id, question, answer)
        with self._connect() as db:
            inserted = db.execute("""
                INSERT INTO exchanges (session, revision, dataset_version, run_id, question, answer)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO NOTHING
            """, values)
            if inserted.rowcount == 0:
                previous = db.execute("""
                    SELECT session, revision, dataset_version, run_id, question, answer
                    FROM exchanges WHERE run_id = ?
                """, (run_id,)).fetchone()
                if previous != values:
                    raise SessionError("同一次运行已提交不同的问答或版本，拒绝重复写入。")
