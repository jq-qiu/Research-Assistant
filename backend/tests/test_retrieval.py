"""业务检索、口径引用与数值证据分开核对。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.olist.agent import PROMPT, olist_registry
from app.retrieval.business import OLIST
from app.runtime.agent import Agent
from tests.test_olist import APPROVED, TOTAL, fixture
from tests.test_semantic import request


class RetrievalTests(unittest.IsolatedAsyncioTestCase):
    def test_lookup_returns_matching_sources_only(self):
        for question, expected in [
            ("GMV 扣除运费吗", "K01"), ("签收晚到率", "K02"), ("老客回购", "K03"),
            ("次月留存率", "K04"), ("差评率", "K05"), ("信用卡分期", "K06"),
            ("跨州运费", "K07"), ("每单件数", "K08"),
        ]:
            self.assertEqual(OLIST.search(question)[0]["id"], expected)
        self.assertFalse(OLIST.search("明天天气怎么样？"))
        self.assertLessEqual(len(OLIST.search("复购、留存率、差评率、信用卡")), 2)

    async def test_retrieval_reaches_generation_and_review_without_becoming_evidence(self):
        with TemporaryDirectory() as directory:
            catalog = fixture(Path(directory) / "db.sqlite3")
            model = AsyncMock()
            model.chat.side_effect = [
                request("inspect_tables"), request("execute_sql", sql=TOTAL, purpose="支付额"),
                {"content": "完成"}, APPROVED,
            ]
            events = []
            result = await Agent(model, olist_registry(catalog), PROMPT).run("支付额多少分？", on_event=events.append)
            self.assertEqual(result.status, "completed", result.answer)
            self.assertEqual([e.data["sources"] for e in events if e.kind == "knowledge.retrieved"], [["K06"]])
            self.assertIn("K06", model.chat.await_args_list[0].args[0][0]["content"])
            self.assertIn("K06 支付与分期", result.answer)
            payload = json.loads(model.chat.await_args.args[0][-1]["content"])
            self.assertEqual(payload["knowledge"][0]["id"], "K06")
            self.assertEqual(len(result.evidence), 1)
            self.assertEqual(result.evidence[0]["data"]["rows"], [[340]])
