"""预览节省模型上下文，报告、审查与提交的原始证据保持完整。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.olist.agent import PROMPT, olist_registry
from app.runtime.agent import Agent
from app.runtime.policy import Policy
from tests.test_olist import APPROVED, fixture
from tests.test_semantic import request


class PageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.registry = olist_registry(fixture(folder / "orders.db"))
        sql = "SELECT '" + "可复核的业务数据" * 15 + "' AS 标记 FROM orders a CROSS JOIN orders b " \
              "CROSS JOIN orders c CROSS JOIN orders d"
        self.query = request("execute_sql", sql=sql, purpose="样例")
        self.model = AsyncMock()

    async def test_preview_then_page_and_full_report(self):
        self.model.chat.side_effect = [
            self.query, request("read_result_page", evidence_id=1, start_row=5), {"content": "完成"}, APPROVED,
        ]
        events = []
        result = await Agent(self.model, self.registry, PROMPT).run("查询样例", on_event=events.append)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertEqual((result.calls, len(result.evidence)), (2, 1))
        self.assertEqual(len(result.evidence[0]["data"]["rows"]), 16)
        self.assertEqual(result.answer.count("标记"), 16)
        replies = [json.loads(m["content"]) for m in self.model.chat.await_args_list[2].args[0] if m["role"] == "tool"]
        self.assertEqual(replies[0]["evidence_id"], 1)
        self.assertEqual(replies[0]["data"]["total_rows"], 16)
        self.assertEqual([r["data"]["next_row"] for r in replies], [5, 9])
        self.assertEqual(len(json.loads(self.model.chat.await_args.args[0][-1]["content"])["result"]["rows"]), 16)
        first = next(e.data for e in events if e.kind == "tool.succeeded")
        self.assertLess(first["context_chars"], first["result_chars"] // 2)

    async def test_no_page_permission_keeps_data_in_context(self):
        self.model.chat.side_effect = [self.query, {"content": "完成"}, APPROVED]
        policy = Policy(frozenset({"execute_sql"}))
        result = await Agent(self.model, self.registry, PROMPT, policy=policy).run("查询样例")
        self.assertEqual(result.status, "completed")
        message = next(m for m in self.model.chat.await_args_list[1].args[0] if m["role"] == "tool")
        self.assertEqual(len(json.loads(message["content"])["data"]["rows"]), 16)

    async def test_cannot_read_another_run_or_unavailable_rows(self):
        self.model.chat.side_effect = [request("read_result_page", evidence_id=1, start_row=1),
                                       self.query, request("read_result_page", evidence_id=1, start_row=20),
                                       {"content": "完成"}, APPROVED]
        events = []
        result = await Agent(self.model, self.registry, PROMPT).run("查询样例", on_event=events.append)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertEqual([e.data["code"] for e in events if e.kind == "tool.failed"], ["bad_request", "bad_request"])
