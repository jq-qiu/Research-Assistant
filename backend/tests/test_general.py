"""只模拟模型消息，表格、执行进程、复算和断点恢复使用真实实现。"""
import asyncio
import unittest
from app.tools.base import ToolError
from app.tools.sandbox import run_python


class SandboxTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_files_network_or_shared_state(self):
        rows = [{"x": "1"}]
        for code, kind in [("open('private.csv').read()", "PermissionError"),
                           ("import socket", "ModuleNotFoundError"),
                           ("raise ValueError('private.csv')", "ValueError"),
                           ("x =", "SyntaxError")]:
            with self.subTest(code=code), self.assertRaisesRegex(ToolError, kind) as error:
                await run_python(code, rows)
            self.assertNotIn("private.csv", str(error.exception))
        self.assertEqual(await run_python("rows.clear()\nlen(rows)", rows), 0)
        self.assertEqual(rows, [{"x": "1"}])
        self.assertEqual(await run_python("len(rows)", rows), 1)

    async def test_limits(self):
        for code, kind in [("while True: pass", "TimeoutError"),
                           ("'A' * 100000000", "MemoryError"), ("print('A' * 2000)", "MemoryError")]:
            with self.subTest(code=code), self.assertRaisesRegex(ToolError, kind):
                async with asyncio.timeout(6):
                    await run_python(code, [])
