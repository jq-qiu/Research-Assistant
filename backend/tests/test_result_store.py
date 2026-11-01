"""大结果随运行保存，校验快照、重复引用和跨进程重放。"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.olist.agent import PROMPT, olist_registry
from app.runtime.agent import Agent
from app.runtime.checkpoint import snapshot, restore
from app.runtime.executor import CallHistory, Receipt
from app.runtime.state import State
from tests.test_olist import APPROVED, fixture
from tests.test_semantic import request


class ResultStoreTests(unittest.IsolatedAsyncioTestCase):
    def test_duplicate_tool_reply_uses_one_record_and_small_fields_stay_inline(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE result_blobs(digest TEXT PRIMARY KEY, body BLOB)")
            text = "长数据" * 1000
            state = State([{"role": "tool", "content": text}], lambda _: None, results_db=db)
            state.evidence = [{"id": 1}, {"large": text}]
            history = CallHistory()
            history.finished["query", "{}"] = Receipt(text)
            saved = snapshot(state, history)
            self.assertEqual(snapshot(state, history), saved)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM result_blobs").fetchone()[0], 2)
            self.assertEqual(saved["evidence"][0], {"id": 1})
            self.assertLess(len(json.dumps(saved)), 700)
            recovered = State([], lambda _: None, results_db=db)
            calls = CallHistory()
            restore(recovered, calls, saved)
            self.assertEqual(recovered.evidence, state.evidence)
            self.assertEqual(recovered.messages, state.messages)
            self.assertEqual(history.finished, calls.finished)

    async def test_durable_replay_and_corrupt_result(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            catalog = fixture(folder / "orders.sqlite3")
            def agent():
                return Agent(model, olist_registry(catalog), PROMPT, checkpoint_dir=folder)
            model = AsyncMock()
            sql = "SELECT '" + "业务数据" * 35 + "' AS 标记 FROM orders a CROSS JOIN orders b CROSS JOIN orders c"
            model.chat.side_effect = [request("execute_sql", sql=sql, purpose="核验"), {"content": "完成"}, APPROVED]
            first = await agent().run("查看测试汇总")
            self.assertEqual(first.status, "completed", first.answer)
            replay = await agent().run(resume_id=first.run_id)
            self.assertEqual((replay.answer, replay.evidence), (first.answer, first.evidence))
            self.assertEqual(model.chat.await_count, 3)
            with closing(sqlite3.connect(folder / f"{first.run_id}.sqlite3", autocommit=True)) as db:
                self.assertGreater(db.execute("SELECT COUNT(*) FROM result_blobs").fetchone()[0], 0)
                db.execute("UPDATE result_blobs SET body=x'00'")
            failed = await agent().run(resume_id=first.run_id)
            self.assertEqual(failed.reason, "checkpoint_error")
            self.assertEqual(failed.evidence, ())
            self.assertIn("校验失败", failed.answer)
