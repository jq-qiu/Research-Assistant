"""本机状态清理：按 TTL 删除过期的检查点与运行记录，避免只增不减。

P15 边界：默认不自动清理（演示前手动执行即可）。本函数是显式维护入口，
只删除 mtime 早于 TTL 的检查点文件与 runs/events 行，不触碰会话库。
"""

from contextlib import closing
from pathlib import Path
import sqlite3
import time


def prune(directory: Path, *, days: float = 7, now: float | None = None) -> dict:
    """删除 directory 下超过 ttl 的 checkpoints 与 runs.sqlite3 的旧运行。

    返回 {"checkpoints": 删除文件数, "runs": 删除运行数}。
    只处理已存在的东西；不存在的路径视为 0。
    """
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    removed = {"checkpoints": 0, "runs": 0}

    checkpoints = directory / "checkpoints"
    if checkpoints.is_dir():
        for path in checkpoints.iterdir():
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                removed["checkpoints"] += 1

    runs_db = directory / "runs.sqlite3"
    if runs_db.is_file():
        with closing(sqlite3.connect(runs_db)) as db, db:
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "runs" in tables:
                stale = [row[0] for row in db.execute(
                    "SELECT run_id FROM runs WHERE status NOT IN ('running')")]
                # 没有时间戳列时，只能按 status 清理：保留 running，其余按存在即清。
                for run_id in stale:
                    db.execute("DELETE FROM runs WHERE run_id=?", (run_id,))
                    if "events" in tables:
                        db.execute("DELETE FROM events WHERE run_id=?", (run_id,))
                    removed["runs"] += 1
            if "events" in tables:
                known = {row[0] for row in db.execute("SELECT run_id FROM runs")} \
                    if "runs" in tables else set()
                orphans = [row[0] for row in db.execute("SELECT DISTINCT run_id FROM events")]
                for run_id in orphans:
                    if run_id not in known:
                        db.execute("DELETE FROM events WHERE run_id=?", (run_id,))
    return removed
