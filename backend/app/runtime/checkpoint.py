"""按运行隔离本地检查点。相同运行只允许一个进程推进，退出后由 SQLite 释放锁。"""

from hashlib import sha256
import json
import sqlite3
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path
from time import monotonic

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.models.usage import TokenUsage

from .events import Event
from .executor import CallHistory, Receipt
from .state import State


class CheckpointError(Exception):
    """可公开的检查点错误，不包含存储路径和用户正文。"""


@asynccontextmanager
async def open_checkpoint(directory: Path | None, run_id: str, resume: bool):
    if directory is None:
        yield None
        return

    path = directory / f"{run_id}.sqlite3"
    if resume and not path.is_file():
        raise CheckpointError("未找到该任务的本地检查点。")
    try:
        directory.mkdir(parents=True, exist_ok=True)
        # 只锁同一运行的调度权，不能占用检查点库本身的写锁。
        with closing(sqlite3.connect(path.with_suffix(".guard"), timeout=0, autocommit=True)) as guard:
            try:
                guard.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                raise CheckpointError("该任务正在其他进程中恢复，请稍后重试。") from None
            if not resume and path.exists():
                raise CheckpointError("该运行 ID 已有检查点，请使用恢复操作。")
            async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
                yield saver
    except (sqlite3.Error, OSError):
        raise CheckpointError("无法读写本地任务检查点。") from None


@contextmanager
def account_for_run(directory: Path | None, state: State, resume: bool):
    """在运行锁内独立提交计数。图节点失败时，已发出的请求也占预算。"""
    if directory is None:
        yield
        return
    path = directory / f"{state.run_id}.sqlite3"
    sink = state.sink
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS result_blobs (
                      digest TEXT PRIMARY KEY, body BLOB NOT NULL)""")
        db.execute("""
            CREATE TABLE IF NOT EXISTS run_events (
                seq INTEGER PRIMARY KEY, turn INTEGER NOT NULL, calls INTEGER NOT NULL,
                active REAL NOT NULL, kind TEXT NOT NULL, stage TEXT,
                prompt INTEGER, completion INTEGER, total INTEGER
            )
        """)
        if resume:
            last = db.execute("SELECT seq, turn, calls, active FROM run_events ORDER BY seq DESC LIMIT 1").fetchone()
            if not last:
                raise CheckpointError("缺少可核对的用量记录，不能恢复任务。")
            state.seq, state.turns, state.calls, elapsed = last
            state.started -= elapsed
            state.token_records = [TokenUsage(*row) for row in db.execute(
                "SELECT prompt, completion, total FROM run_events WHERE kind = 'model.usage' ORDER BY seq"
            )]

        def persist(event: Event):
            data = event.data
            db.execute("INSERT INTO run_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                event.seq, event.turn, state.calls, monotonic() - state.started, event.kind,
                data.get("stage"), data.get("prompt_tokens"), data.get("completion_tokens"),
                data.get("total_tokens"),
            ))
            sink(event)

        state.sink = persist
        state.results_db = db
        try:
            yield
        finally:
            state.results_db = None
            state.sink = sink


def _pack(state: State, value: str | dict) -> str | dict:
    """同一运行的大结果只保存一次。快照只引用当前运行库里的不可变内容。"""
    db = state.results_db
    if db is None:
        return value
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(data) < 2048:
        return value
    digest = sha256(data).hexdigest()
    db.execute("INSERT OR IGNORE INTO result_blobs VALUES (?, ?)", (digest, data))
    return {"result_blob": digest}


def _unpack(state: State, value: str | dict) -> str | dict:
    if not isinstance(value, dict) or value.keys() != {"result_blob"}:
        return value
    db = state.results_db
    if db is None:
        raise CheckpointError("没有可用的工具结果库。")
    digest = value["result_blob"]
    row = db.execute("SELECT body FROM result_blobs WHERE digest=?", (digest,)).fetchone()
    if not row or not isinstance(row[0], bytes) or sha256(row[0]).hexdigest() != digest:
        raise CheckpointError("工具结果缺失或校验失败，请重新发起分析。")
    return json.loads(row[0])


def _messages(state: State, messages: list[dict], transform) -> list[dict]:
    return [{**m, "content": transform(state, m["content"])} if m["role"] == "tool" else m for m in messages]


def snapshot(state: State, calls: CallHistory) -> dict:
    # 只保存恢复所需字段。不要序列化客户端、事件回调、鉴权配置或模型内部推理。
    return {
        "messages": _messages(state, state.messages, _pack),
        "evidence": [_pack(state, item) for item in state.evidence],
        "finished": [[name, args, _pack(state, r.content), r.error] for (name, args), r in calls.finished.items()],
        "retry": [list(key) for key in calls.retry],
        "session": state.session_name, "session_revision": state.session_revision,
    }


def restore(state: State, calls: CallHistory, saved: dict) -> None:
    if state.session_name != saved["session"]:
        raise CheckpointError("会话名与原任务不一致，请使用原会话设置。")
    messages = _messages(state, saved["messages"], _unpack)
    evidence = [_unpack(state, item) for item in saved["evidence"]]
    finished = {(name, args): Receipt(_unpack(state, content), error=error)
                for name, args, content, error in saved["finished"] if error != "needs_input"}
    state.messages, state.evidence = messages, evidence
    state.session_revision = saved["session_revision"]
    calls.finished = finished
    calls.retry = {tuple(key) for key in saved["retry"]}
