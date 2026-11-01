"""未知快照必须先核对表结构，资料不足时不读业务行。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from app.olist.snapshot import snapshot_prompt, snapshot_registry
from app.runtime.agent import Agent
from tests.test_olist import fixture


class SnapshotTests(IsolatedAsyncioTestCase):
    async def test_schema_check_precedes_sql(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        model = AsyncMock()
        catalog = fixture(directory / "orders.db")
        agent = Agent(model, snapshot_registry(catalog), snapshot_prompt(catalog))
        for response, expected in [
            ('{"decision":"clarify","feedback":"请提供技师姓名字段"}', "needs_input"),
            ('{"decision":"retry","feedback":"先查询"}', "failed"),
            ("格式错误", "failed"),
        ]:
            model.chat.return_value = {"content": response}
            result = await agent.run("按技师姓名计算工时")
            self.assertEqual((result.status, result.calls), (expected, 0))
            self.assertFalse(result.evidence)
            self.assertIn("order_id", model.chat.await_args.args[0][-1]["content"])
