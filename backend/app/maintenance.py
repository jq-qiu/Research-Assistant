"""本机状态清理：按 TTL 删除过期的检查点与运行记录，避免只增不减。

P15 边界：默认不自动清理（演示前手动执行即可）。本函数是显式维护入口，
只删除超过 TTL 的检查点文件、runs/events/conversations 行；不触碰
uploads 与会话库（sessions.sqlite3）。正在运行的任务始终保留。
"""

from contextlib import closing
from pathlib import Path
import sqlite3
import time


def _run_ids(db, tables: set[str]) -> set[str]:
    if "runs" not in tables:
        return set()
    return {row[0] for row in db.execute("SELECT run_id FROM runs")}


def _stale_runs(db, tables: set[str], cutoff: float, fallback: float) -> list[str]:
    if "runs" not in tables:
        return []
    columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
    has_time = "created_at" in columns
    query = ("SELECT run_id, status, created_at FROM runs" if has_time
             else "SELECT run_id, status, NULL FROM runs")
    stale = []
    for run_id, status, created_at in db.execute(query):
        if status == "running":
            continue
        # 旧库没有创建时间列时退回 runs.sqlite3 的文件时间：宁可少删，不误删刚写入的记录。
        when = float(created_at) if created_at is not None else fallback
        if when < cutoff:
            stale.append(run_id)
    return stale


def prune(directory: Path, *, days: float = 7, now: float | None = None) -> dict:
    """删除 directory 下超过 ttl 的 checkpoints 与 runs.sqlite3 的旧运行。

    返回 {"checkpoints": 删除检查点数, "runs": 删除运行数, "conversations": 删除会话关联数}。
    只处理已存在的东西；不存在的路径视为 0。
    """
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    removed = {"checkpoints": 0, "runs": 0, "conversations": 0}

    checkpoints = directory / "checkpoints"
    if checkpoints.is_dir():
        for path in checkpoints.iterdir():
            if not path.is_file() or path.stat().st_mtime >= cutoff:
                continue
            if path.suffix == ".sqlite3":
                path.unlink(missing_ok=True)
                path.with_suffix(".guard").unlink(missing_ok=True)
                removed["checkpoints"] += 1
            elif path.suffix == ".guard" and not path.with_suffix(".sqlite3").exists():
                # 只有主检查点已被删除时才需要收拾遗留的锁文件。
                path.unlink(missing_ok=True)

    runs_db = directory / "runs.sqlite3"
    if runs_db.is_file():
        fallback = runs_db.stat().st_mtime
        with closing(sqlite3.connect(runs_db)) as db, db:
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            for run_id in _stale_runs(db, tables, cutoff, fallback):
                db.execute("DELETE FROM runs WHERE run_id=?", (run_id,))
                if "events" in tables:
                    db.execute("DELETE FROM events WHERE run_id=?", (run_id,))
                if "conversations" in tables:
                    removed["conversations"] += db.execute(
                        "DELETE FROM conversations WHERE run_id=?", (run_id,)).rowcount
                removed["runs"] += 1
            known = _run_ids(db, tables)
            # 运行被删后遗留的事件与会话关联不再是可回放的对话，一并清掉。
            if "events" in tables:
                orphans = [row[0] for row in db.execute("SELECT DISTINCT run_id FROM events")]
                for run_id in orphans:
                    if run_id not in known:
                        db.execute("DELETE FROM events WHERE run_id=?", (run_id,))
            if "conversations" in tables:
                orphans = [row[0] for row in db.execute("SELECT run_id FROM conversations")]
                for run_id in orphans:
                    if run_id not in known:
                        removed["conversations"] += db.execute(
                            "DELETE FROM conversations WHERE run_id=?", (run_id,)).rowcount
    return removed
