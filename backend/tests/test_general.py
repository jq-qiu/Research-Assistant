"""只模拟模型消息，表格、执行进程、复算和断点恢复使用真实实现。"""
import asyncio
import csv
import tempfile
import unittest
from pathlib import Path
from app.tools.base import ToolError
from app.tools.shares import requested_rank
from app.tools.sandbox import run_python
from app.tools.tabular import Calculation, aggregate, load_csv


ORDERS = Path(__file__).resolve().parents[2] / "examples" / "orders.csv"


class TableTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "input.csv"

    def test_bad_inputs(self):
        for text in ("", "x,x \n1,2", "x\n", "x,y\n1", "a\n" + "1\n" * 10001,
                     "a\n" + "x" * 1048576, 'a\n"unterminated'):
            with self.subTest(prefix=text[:10]):
                self.path.write_text(text, encoding="utf-8")
                with self.assertRaises((ValueError, csv.Error)):
                    load_csv(self.path)

    def test_independent_calculations(self):
        self.path.write_text("渠道,amount,qty\nA,0.1,2\nA,0.2,1\nB,0.4,0\n", encoding="utf-8-sig")
        table = load_csv(self.path)
        self.assertEqual(table.profile()["columns"]["amount"]["kind"], "number")
        for operation, column, other, expected in [
            ("count", None, None, 3), ("distinct", "渠道", None, 2),
            ("sum", "amount", None, 0.7), ("min", "amount", None, 0.1),
            ("mean", "amount", None, 7/30), ("max", "amount", None, 0.4),
            ("median", "amount", None, 0.2), ("ratio", "amount", "qty", 7/30),
            ("sum_product", "amount", "qty", 0.4),
        ]:
            spec = Calculation(operation=operation, column=column, other=other)
            with self.subTest(operation=operation):
                self.assertEqual(aggregate(table, spec), {"总体": expected})
        for kwargs in [dict(operation="sum", column="渠道"), dict(operation="count", column="a"),
                       dict(operation="mean", column="absent"), dict(operation="ratio", column="qty"),
                       dict(operation="count", filters={"渠道": "C"}),
                       dict(operation="ratio", column="amount", other="qty", filters={"渠道": "B"})]:
            with self.assertRaises(ToolError):
                aggregate(table, Calculation(**kwargs))

    def test_large_integer_product_is_rejected_before_checkpointing(self):
        self.path.write_text("单价,数量\n1000000000000000,1000000000000000\n", encoding="utf-8")
        with self.assertRaisesRegex(ToolError, "整数范围"):
            aggregate(load_csv(self.path), Calculation(operation="sum_product", column="单价", other="数量"))

    def test_only_clear_rank_share_questions_require_selection(self):
        for question, n in [
            ("前两名合计占全部销售额的百分比", 2), ("TOP 3 的贡献率", 3), ("前十二组的份额", 12),
            ("前两个月的占比", None), ("前两名各自的占比", None), ("列出前两名，不需要占比", None),
            ("前两名的销售额", None), ("前 20% 客户的销售额占比", None),
        ]:
            with self.subTest(question=question):
                self.assertEqual(requested_rank(question), n)

    def test_scope_is_locked_and_conditions_are_order_independent(self):
        table = load_csv(ORDERS, filters={"状态": "已支付"})
        self.assertEqual(len(table.rows), 6)
        self.assertNotEqual(table.version, load_csv(ORDERS).version)
        self.assertEqual(load_csv(ORDERS, filters={"区域": "华东", "状态": "已支付"}).version,
                         load_csv(ORDERS, filters={"状态": "已支付", "区域": "华东"}).version)
        self.assertEqual(aggregate(table, Calculation(operation="count")), {"总体": 6})
        with self.assertRaises(ToolError):
            aggregate(table, Calculation(operation="count", filters={"状态": "已退款"}))
        with self.assertRaises(ValueError):
            load_csv(ORDERS, filters={"区域": "不存在"})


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
