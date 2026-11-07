"""按运行隔离本地检查点。相同运行只允许一个进程推进，退出后由 SQLite 释放锁。"""

import sqlite3
from contextlib import asynccontextmanager, closing
from dataclasses import asdict
from pathlib import Path
from time import monotonic

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.models.usage import TokenUsage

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
            async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
                yield saver
    except (sqlite3.Error, OSError):
        raise CheckpointError("无法读写本地任务检查点。") from None


def snapshot(state: State, calls: CallHistory) -> dict:
    # 只保存恢复所需字段。不要序列化客户端、事件回调、鉴权配置或模型内部推理。
    return {
        "seq": state.seq, "turns": state.turns, "calls": state.calls,
        "active": monotonic() - state.started,
        "messages": list(state.messages), "evidence": list(state.evidence),
        "usage": [asdict(item) for item in state.token_records],
        "finished": [[name, args, r.content, r.error] for (name, args), r in calls.finished.items()],
        "retry": [list(key) for key in calls.retry],
        "session": state.session_name, "session_revision": state.session_revision,
    }


def restore(state: State, calls: CallHistory, saved: dict) -> None:
    if state.session_name != saved["session"]:
        raise CheckpointError("会话名与原任务不一致，请使用原会话设置。")
    state.seq = saved["seq"] + 1
    state.turns = saved["turns"]
    state.calls = saved["calls"]
    state.started -= saved["active"]
    state.messages = list(saved["messages"])
    state.evidence = list(saved["evidence"])
    state.token_records = [TokenUsage(**record) for record in saved["usage"]]
    state.session_revision = saved["session_revision"]
    calls.finished = {(name, args): Receipt(content, error=error)
                      for name, args, content, error in saved["finished"] if error != "needs_input"}
    calls.retry = {tuple(key) for key in saved["retry"]}
