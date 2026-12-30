"""单进程后台任务。订阅者只读已提交的事件，不能持有或取消执行任务。"""

import asyncio
import json
import logging
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

from app.runtime.agent import Agent
from app.runtime.events import Event


_RUNS = """
    SELECT r.*, c.session_id, c.parent_id,
           (SELECT link.run_id FROM conversations link
            WHERE link.session_id=c.session_id AND link.rowid>c.rowid
            ORDER BY link.rowid LIMIT 1) AS next_id
    FROM runs r LEFT JOIN conversations c ON c.run_id=r.run_id
"""


class Conflict(Exception):
    """任务当前状态不允许该操作。"""


class RunManager:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        # 防止第二个服务误把正在运行的任务标为中断。进程退出时锁自动释放。
        self.guard = sqlite3.connect(directory / "server.guard", timeout=0, autocommit=True)
        try:
            self.guard.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            self.guard.close()
            raise RuntimeError("该任务目录已有服务使用，请只启动一个进程。") from None
        self.db = sqlite3.connect(directory / "runs.sqlite3", autocommit=False)
        self.db.row_factory = sqlite3.Row
        self.tasks: dict[str, asyncio.Task] = {}
        self.signals: dict[str, asyncio.Event] = {}
        self.closing = False
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY, dataset TEXT NOT NULL, question TEXT NOT NULL,
                    status TEXT NOT NULL, last_seq INTEGER NOT NULL,
                    created_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL))
                );
                CREATE TABLE IF NOT EXISTS events (
                    run_id TEXT NOT NULL, seq INTEGER NOT NULL, turn INTEGER NOT NULL,
                    elapsed_ms INTEGER NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY (run_id, seq)
                );
                CREATE TABLE IF NOT EXISTS conversations (
                    run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, parent_id TEXT
                );
                CREATE INDEX IF NOT EXISTS by_parent ON conversations(parent_id);
                CREATE INDEX IF NOT EXISTS by_session ON conversations(session_id);
            """)
            # 旧库补 created_at：已有记录按升级时刻计，避免刚升级就被 TTL 清理当成过期数据。
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(runs)")}
            if "created_at" not in columns:
                self.db.execute("ALTER TABLE runs ADD COLUMN created_at REAL")
                self.db.execute("UPDATE runs SET created_at=? WHERE created_at IS NULL", (time.time(),))
        for row in self.db.execute("SELECT run_id FROM runs WHERE status='running'").fetchall():
            self._boundary(row["run_id"], "run.interrupted", {}, "interrupted")

    def get(self, run_id: str) -> dict:
        row = self.db.execute(_RUNS + " WHERE r.run_id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return dict(row)

    def recent(self) -> list[dict]:
        return [dict(row) for row in self.db.execute(_RUNS + " ORDER BY r.rowid DESC LIMIT 30")]

    def sessions(self) -> list[dict]:
        """先按会话归并再取最近 30 条。没有会话的离线演示各自独立。"""
        return [dict(row) for row in self.db.execute("""
            WITH grouped AS (
                SELECT MIN(r.rowid) AS first_row, MAX(r.rowid) AS last_row, COUNT(*) AS rounds
                FROM runs r LEFT JOIN conversations c ON c.run_id=r.run_id
                GROUP BY COALESCE(c.session_id, r.run_id)
                ORDER BY last_row DESC LIMIT 30
            )
            SELECT first.run_id, first.question, first.dataset, c.session_id, grouped.rounds,
                   last.run_id AS latest_id, last.status
            FROM grouped JOIN runs first ON first.rowid=first_row JOIN runs last ON last.rowid=last_row
            LEFT JOIN conversations c ON c.run_id=first.run_id
            ORDER BY last_row DESC
        """)]

    def conversation(self, run: dict) -> list[dict]:
        """从任意一轮定位整段对话。快照后的新事件由各轮的 last_seq 接续。"""
        rows = self.db.execute(_RUNS + """
            WHERE c.session_id=? OR r.run_id=? ORDER BY r.rowid
        """, (run["session_id"], run["run_id"]))
        turns = []
        for row in rows:
            events = self.db.execute("""
                SELECT seq, elapsed_ms, kind, data FROM events WHERE run_id=? AND seq<=? ORDER BY seq
            """, (row["run_id"], row["last_seq"]))
            turns.append({**row, "events": [{**event, "data": json.loads(event["data"])} for event in events]})
        return turns

    def _append(self, run_id: str, kind: str, data: dict, *, turn: int = 0, elapsed_ms: int = 0,
                status: str = "running") -> None:
        # 网页还会收到服务中断和补充说明，序号独立于计算检查点。状态与事件一起提交。
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False)
        with self.db:
            seq, = self.db.execute(
                "UPDATE runs SET last_seq=last_seq+1, status=? WHERE run_id=? RETURNING last_seq",
                (status, run_id),
            ).fetchone()
            self.db.execute("INSERT INTO events VALUES (?,?,?,?,?,?)",
                            (run_id, seq, turn, elapsed_ms, kind, payload))
        if signal := self.signals.get(run_id):
            signal.set()
            signal.clear()

    def _boundary(self, run_id: str, kind: str, data: dict, status: str) -> None:
        last = self.db.execute("SELECT turn, elapsed_ms FROM events WHERE run_id=? ORDER BY seq DESC LIMIT 1",
                               (run_id,)).fetchone()
        turn, elapsed = last or (0, 0)
        self._append(run_id, kind, data, turn=turn, elapsed_ms=elapsed, status=status)

    def start(self, agent: Agent, dataset: str, question: str, *, parent_id: str | None = None) -> dict:
        if not question.strip():
            raise ValueError("请输入分析问题")
        run_id = uuid4().hex
        with self.db:
            if parent_id:
                parent = self.get(parent_id)
                if (parent["status"] not in {"completed", "failed", "stopped", "cancelled", "interrupted"}
                        or not agent.session
                        or agent.session.name != parent["session_id"] or dataset != parent["dataset"]):
                    raise Conflict("请等待当前分析结束或补充说明后，在同一份数据上追问。")
                if parent["next_id"]:
                    raise Conflict("本轮已有追问，请刷新后打开下一轮。")
            self.db.execute(
                "INSERT INTO runs (run_id, dataset, question, status, last_seq, created_at) "
                "VALUES (?,?,?,'running',0,?)", (run_id, dataset, question, time.time()))
            if agent.session:
                self.db.execute("INSERT INTO conversations VALUES (?,?,?)", (run_id, agent.session.name, parent_id))
        self._schedule(agent, run_id, question, resume=False)
        return self.get(run_id)

    def resume(self, agent: Agent, run_id: str, supplement: str) -> dict:
        run = self.get(run_id)
        if run["next_id"]:
            raise Conflict("已有更新的追问，无法恢复旧任务。")
        status = run["status"]
        if status == "failed":
            last = self.db.execute("SELECT data FROM events WHERE run_id=? AND seq=?",
                                   (run_id, run["last_seq"])).fetchone()
            if json.loads(last["data"]).get("reason") == "model_error":
                status = "interrupted"
        if run_id in self.tasks or status not in {"needs_input", "interrupted"}:
            raise Conflict("只有等待补充、模型调用失败或已中断的任务可以继续。")
        if (run["status"] == "needs_input") != bool(supplement.strip()):
            raise Conflict("等待补充时请填写说明，中断恢复时请保留原问题。")
        self._boundary(run_id, "run.resuming", {"supplement": supplement}, "running")
        self._schedule(agent, run_id, supplement, resume=True)
        return self.get(run_id)

    def _schedule(self, agent: Agent, run_id: str, text: str, *, resume: bool) -> None:
        self.signals[run_id] = asyncio.Event()
        task = asyncio.create_task(self._drive(agent, run_id, text, resume))
        self.tasks[run_id] = task
        task.add_done_callback(lambda t: self._finished(run_id, t))

    async def _drive(self, agent: Agent, run_id: str, text: str, resume: bool) -> None:
        terminal = result = None

        def publish(event: Event):
            nonlocal terminal
            # 等退出检查点上下文、释放写锁后才允许继续任务。
            if event.kind.startswith("run.") and event.kind != "run.started":
                terminal = event
                return
            data = {k: v for k, v in event.data.items() if k != "call_id"}
            self._append(run_id, event.kind, data, turn=event.turn, elapsed_ms=event.elapsed_ms)

        try:
            result = await agent.run(text, on_event=publish, run_id=None if resume else run_id,
                                     resume_id=run_id if resume else None)
        finally:
            if terminal is not None:
                data = dict(terminal.data)
                kind = terminal.kind
                if kind == "run.cancelled" and self.closing:
                    kind = "run.interrupted"
                if kind == "run.completed" and result is not None:
                    data["evidence"] = [
                        {"id": i, "name": item["name"], "summary": item["summary"], "data": item["data"]}
                        for i, item in enumerate(result.evidence, 1)
                    ]
                self._append(run_id, kind, data, turn=terminal.turn, elapsed_ms=terminal.elapsed_ms,
                             status=kind.removeprefix("run."))

    def _finished(self, run_id: str, task: asyncio.Task) -> None:
        # 首轮调度前就被取消的协程不会进入函数体，必须在这里兜底。
        try:
            cancelled = task.cancelled()
            if not cancelled and (error := task.exception()):
                logging.error("后台任务 %s 异常结束，类型 %s", run_id, type(error).__name__)
            if self.get(run_id)["status"] == "running":
                status = ("interrupted" if self.closing else "cancelled") if cancelled else "failed"
                self._boundary(run_id, f"run.{status}", {}, status)
        finally:
            del self.tasks[run_id]
            self.signals.pop(run_id).set()

    async def cancel(self, run_id: str) -> dict:
        if task := self.tasks.get(run_id):
            if not task.cancelling():
                task.cancel()
            await asyncio.wait([task])
        return self.get(run_id)

    async def subscribe(self, run_id: str, after: int = 0) -> AsyncIterator[Event]:
        if not 0 <= after <= self.get(run_id)["last_seq"]:
            raise Conflict("事件序号超出范围，请从头读取。")
        while True:
            # 回放和追赶实时进度走同一个查询。每位读者有自己的游标，慢读者不积压内存。
            rows = self.db.execute(
                "SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT 32", (run_id, after),
            ).fetchall()
            if rows:
                for row in rows:
                    after = row["seq"]
                    yield Event(run_id, after, row["turn"], row["elapsed_ms"], row["kind"], json.loads(row["data"]))
            elif signal := self.signals.get(run_id):
                # 同一事件循环内，查空与注册等待之间没有其他挂起点。
                await signal.wait()
            else:
                return

    async def close(self) -> None:
        self.closing = True
        pending = list(self.tasks.values())
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.wait(pending)
        self.db.close()
        self.guard.close()
