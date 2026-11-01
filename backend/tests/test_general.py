"""只模拟模型消息，表格、执行进程、复算和断点恢复使用真实实现。"""

import asyncio
import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.__main__ import main
from app.models.client import ModelError
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.runtime.policy import Policy
from app.runtime.trace import write_trace
from app.tools.base import ToolError
from app.tools.general import GENERAL_PROMPT, general_registry
from app.tools.shares import requested_rank
from app.tools.sandbox import run_python
from app.tools.exploration import Exploration, explore
from app.tools.tabular import Calculation, aggregate, load_csv
from tests.test_semantic import decision, request


ORDERS = Path(__file__).resolve().parents[2] / "examples" / "orders.csv"
METRIC = dict(operation="sum_product", column="单价", other="数量",
              group_by="区域", filters={"状态": "已支付"})
TOP = """ranked = sorted(rows, key=lambda r: -r['value'])
{'selected_groups': [r['group'] for r in ranked[:2]]}"""
PROFILE = request("profile_csv")
COMPUTE = request("aggregate_csv", **METRIC)
SELECT = request("execute_python", purpose="前两组占比", source_id=1, code=TOP)
RANK = request("top_share", source_id=1, top_n=2)
END = {"content": "华南第一，收入 99999 元"}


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


class GeneralAgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.table = load_csv(ORDERS)
        self.events = []

    def agent(self, *messages, hybrid=True, **kwargs):
        model = AsyncMock()
        model.chat.side_effect = messages
        return Agent(model, general_registry(self.table, semantic_review=hybrid), GENERAL_PROMPT, **kwargs)

    async def test_invalid_output_never_becomes_evidence(self):
        for code in ["True", "None", "'敏感文本'", "float('nan')", "float('inf')",
                     "rows", "10**100", "{'x': [1]}", "{'x': True}", "{'控制\\n字符': 1}",
                     "{'selected_groups':['华北']}", "{'x':1,'selected_groups':['华北']}"]:
            with self.subTest(code=code), self.assertRaises(ToolError):
                await explore(self.table, Exploration(purpose="测试", code=code), ())

    async def test_wrong_column_and_unsupported_groups_can_be_corrected(self):
        agent = self.agent(
            PROFILE, COMPUTE, request("execute_python", purpose="排名", source_id=1, code="rows[0]['单价']"),
            request("execute_python", purpose="排名", source_id=1, code="{'selected_groups':['华南','华南']}"),
            SELECT, END, decision("approve", 1, 2),
        )
        result = await agent.run("已支付订单按区域求销售额和前两名占比", on_event=self.events.append)
        self.assertEqual((result.status, result.calls, len(result.evidence)), ("completed", 5, 2))
        self.assertEqual(result.evidence[0]["data"]["values"], {"华北": 181, "华东": 170, "华南": 93})
        self.assertIn("华北 181，华东 170，华南 93", result.answer)
        self.assertIn("79.05%", result.answer)
        self.assertEqual(result.evidence[1]["data"]["values"]["选中合计"], 351)
        self.assertEqual(result.evidence[1]["data"]["input_rows"], 3)
        verified = next(e for e in self.events if e.kind == "verification.passed")
        self.assertEqual(verified.data["fact_sources"], ((1,), (1, 2)))
        self.assertNotIn("99999", result.answer)
        calls = agent.model.chat.await_args_list
        self.assertNotIn("A001", str(calls))
        self.assertEqual(json.loads(calls[2].args[0][-1]["content"])["evidence_id"], 1)
        self.assertIn("KeyError", calls[3].args[0][-1]["content"])
        self.assertIn("不重复", calls[4].args[0][-1]["content"])
        self.assertEqual(calls[-1].kwargs["tools"], [])
        self.assertNotIn("ranked", str(calls[-1]))
        trace = io.StringIO()
        for event in self.events:
            write_trace(event, trace)
        for text in ("已支付", "华北", "ranked"):
            self.assertNotIn(text, trace.getvalue())

    async def test_simple_statistics_do_not_start_a_sandbox(self):
        with patch("app.tools.exploration.run_python") as runner:
            result = await self.agent(PROFILE, COMPUTE, END, hybrid=False).run("统计销售额")
        runner.assert_not_called()
        self.assertIn("华北 181", result.answer)
        self.assertEqual(result.evidence[0]["data"]["check"], "aggregate")

    async def test_rank_uses_group_evidence_with_no_sandbox(self):
        total = request("aggregate_csv", operation="count")
        rank = request("top_share", source_id=2, top_n=2)
        with patch("app.tools.exploration.run_python") as runner:
            result = await self.agent(total, COMPUTE, rank, END, decision("approve", 1, 2, 3)).run("前两名占比")
        runner.assert_not_called()
        self.assertEqual(result.status, "completed")
        share = result.evidence[2]["data"]
        self.assertEqual((share["source_id"], share["top_n"]), (2, 2))
        self.assertEqual(share["selected_groups"], ["华北", "华东"])
        self.assertEqual(share["values"], {"选中合计": 351, "全部合计": 444, "占比（%）": 79.054054})

    async def test_rank_rejects_unverified_numbers_wrong_groups_and_wrong_n(self):
        attempts = [
            request("execute_python", purpose="占比", code="79.05"),
            request("execute_python", purpose="占比", source_id=1, code="{'pct': 79.05}"),
            request("execute_python", purpose="选组", source_id=1, code="{'selected_groups':['华北','华南']}"),
            request("top_share", source_id=1, top_n=1),
        ]
        agent = self.agent(COMPUTE, *attempts, RANK, END, hybrid=False)
        result = await agent.run("前两组贡献率", on_event=self.events.append)
        self.assertEqual(sum(e.kind == "tool.failed" for e in self.events), len(attempts))
        self.assertEqual([item["name"] for item in result.evidence], ["aggregate_csv", "top_share"])
        self.assertIn("79.05%", result.answer)

    async def test_missing_rank_requires_repair_before_model_review(self):
        agent = self.agent(COMPUTE, END, RANK, END, decision("approve", 1, 2))
        result = await agent.run("给出前两名合计占比", on_event=self.events.append)
        self.assertIn("79.05%", result.answer)
        failed = [e.data["code"] for e in self.events if e.kind == "verification.failed"]
        self.assertEqual(failed, ["missing_top_share"])
        self.assertIn("top_share", agent.model.chat.await_args_list[2].args[0][-1]["content"])

    async def test_other_table_count_ties_and_insufficient_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "issues.csv"
            path.write_text("类型\nC\nA\nD\nB\nB\nB\n", encoding="utf-8")
            self.table = load_csv(path)
        grouped = request("aggregate_csv", operation="count", group_by="类型")
        rank = request("top_share", source_id=1, top_n=3)
        result = await self.agent(grouped, rank, END, hybrid=False).run("工单量 TOP 3 的占比")
        self.assertEqual(result.evidence[-1]["data"]["selected_groups"], ["B", "A", "C"])
        self.assertIn("83.33%", result.answer)
        too_many = request("top_share", source_id=1, top_n=5)
        limited = await self.agent(grouped, too_many, END, END, hybrid=False).run("前五名合计占比")
        self.assertEqual(limited.reason, "insufficient_evidence")
        self.assertEqual(len(limited.evidence), 1)

    async def test_custom_metric_on_filtered_snapshot_is_marked_exploratory(self):
        self.table = load_csv(ORDERS.with_name("delivery.csv"), filters={"状态": "已签收"})
        query = request("execute_python", purpose="平均逾期小时数",
                        code="sum(max(0, int(r['实际小时']) - int(r['预计小时'])) for r in rows)/len(rows)")
        result = await self.agent(query, END, decision("approve", 1)).run("平均逾期时间", on_event=self.events.append)
        self.assertIn("未独立复算", result.answer)
        self.assertIn("状态=已签收", result.answer)
        self.assertEqual(result.evidence[0]["data"]["values"], {"结果": 1.8})
        self.assertEqual(next(e for e in self.events if e.kind == "verification.passed").data["code"], "exploratory")

    async def test_same_batch_cannot_read_uncommitted_result(self):
        batch = {"tool_calls": [*COMPUTE["tool_calls"], *SELECT["tool_calls"]]}
        batch["tool_calls"][0] = {**batch["tool_calls"][0], "id": "第一项"}
        result = await self.agent(batch, SELECT, END, hybrid=False).run("前两组占比", on_event=self.events.append)
        self.assertEqual(next(e for e in self.events if e.kind == "tool.failed").data["code"], "missing_evidence")
        self.assertIn("79.05%", result.answer)

    async def test_cannot_forge_or_reuse_untrusted_aggregate(self):
        spec = Exploration(purpose="排名", source_id=1, code=TOP)
        for name, version in [("aggregate_csv", "other"), ("execute_python", self.table.version)]:
            with self.assertRaises(ToolError):
                await explore(self.table, spec, ({"name": name, "dataset_version": version},))

    async def test_review_requires_additional_metric(self):
        agent = self.agent(COMPUTE, END, decision("missing"),
                           request("aggregate_csv", operation="count"),
                           decision("approve", 1, 2))
        result = await agent.run("统计各区域已支付金额和全部订单行数")
        self.assertEqual(result.status, "completed")
        self.assertIn("行数为 7", result.answer)
        self.assertEqual(len(result.evidence), 2)

    async def test_review_must_cover_intermediate_results_too(self):
        self.table = load_csv(ORDERS.with_name("delivery.csv"), filters={"状态": "已签收"})
        queries = [request("aggregate_csv", operation="mean", column=name) for name in ("预计小时", "实际小时")]
        delay = request("execute_python", purpose="平均逾期小时数",
                        code="sum(max(0, int(r['实际小时']) - int(r['预计小时'])) for r in rows)/len(rows)")
        for ids, reason in [([3], "invalid_verdict"), ([1, 2, 3], "answered")]:
            agent = self.agent(*queries, delay, END, decision("approve", *ids))
            result = await agent.run("平均逾期小时数")
            self.assertEqual(result.reason, reason)
            material = json.loads(agent.model.chat.await_args.args[0][-1]["content"])
            self.assertEqual(material["required_ids"], [1, 2, 3])

    async def test_reviewer_sees_actual_columns_before_accepting_a_substitute(self):
        agent = self.agent(COMPUTE, END, decision("clarify"))
        result = await agent.run("各区域单位成本与数量的乘积之和是多少？")
        self.assertEqual(result.status, "needs_input")
        review = json.loads(agent.model.chat.await_args.args[0][-1]["content"])
        self.assertEqual(review["columns"], list(self.table.columns))
        self.assertNotIn("单位成本", review["columns"])
        self.assertNotIn("A001", str(review))
        self.assertNotIn("181", result.answer)

    async def test_zero_denominator_pauses_even_with_partial_evidence(self):
        self.table = load_csv(ORDERS.with_name("inspection.csv"), filters={"车间": "乙"})
        first = request("aggregate_csv", operation="sum", column="合格数")
        ratio = request("aggregate_csv", operation="ratio", column="合格数", other="抽检数")
        agent = self.agent(first, ratio, END, decision("approve", 1))
        result = await agent.run("合格数合计除以抽检数合计")
        self.assertEqual(result.status, "needs_input")
        self.assertEqual(agent.model.chat.await_count, 2)
        self.assertIn("抽检数", result.answer)
        self.assertIn("合计为零", result.answer)
        self.assertNotIn("[1]", result.answer)

    async def test_no_fabrication_without_verified_evidence(self):
        for agent, reason in [
            (self.agent(PROFILE, END), "no_evidence"),
            (self.agent(COMPUTE, END, policy=Policy(frozenset({"profile_csv"}))), "no_evidence"),
            (self.agent(COMPUTE, END, decision("approve", 2)), "invalid_verdict"),
            (self.agent(COMPUTE, budget=Budget(max_turns=1)), "turn_limit"),
        ]:
            with self.subTest(reason=reason):
                result = await agent.run("统计金额")
                self.assertEqual(result.reason, reason)

    async def test_corrected_question_drops_obsolete_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            options = dict(checkpoint_dir=Path(tmp), hybrid=False)
            paused = await self.agent(COMPUTE, request("clarify_csv"), **options).run("查销售额")
            self.assertEqual(paused.status, "needs_input")
            count = request("aggregate_csv", operation="count")
            result = await self.agent(count, END, **options).run("只查行数", resume_id=paused.run_id)
            self.assertEqual(result.answer, "[1] 行数为 7。")
            replay = await self.agent(**options).run(resume_id=paused.run_id)
            self.assertEqual(replay, result)

    async def test_checkpoint_restores_aggregate_but_cannot_change_scope_or_executor(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.table = load_csv(ORDERS, filters={"状态": "已支付"})
            options = dict(checkpoint_dir=Path(tmp), hybrid=False)
            failed = await self.agent(COMPUTE, ModelError("模拟请求中断"), **options).run("前两组贡献率")
            self.assertEqual(failed.reason, "model_error")
            resumed = await self.agent(SELECT, END, **options).run(resume_id=failed.run_id)
            self.assertIn("79.05%", resumed.answer)
            self.assertEqual(len(resumed.evidence), 2)
            other = Agent(AsyncMock(), general_registry(self.table, semantic_review=False, docker=True),
                          GENERAL_PROMPT, checkpoint_dir=Path(tmp))
            self.assertEqual((await other.run(resume_id=failed.run_id)).reason, "checkpoint_error")
            self.table = load_csv(ORDERS)
            changed = await self.agent(**options).run(resume_id=failed.run_id)
            self.assertEqual(changed.reason, "checkpoint_error")

    async def test_clarification_cannot_drop_locked_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            options = dict(checkpoint_dir=Path(tmp), hybrid=False)
            self.table = load_csv(ORDERS, filters={"状态": "已支付"})
            paused = await self.agent(request("clarify_csv"), **options).run("看订单")
            self.assertEqual(paused.status, "needs_input")
            self.table = load_csv(ORDERS)
            changed = await self.agent(**options).run("只查行数", resume_id=paused.run_id)
            self.assertEqual(changed.reason, "checkpoint_error")
            self.table = load_csv(ORDERS, filters={"状态": "已支付"})
            count = request("aggregate_csv", operation="count")
            resumed = await self.agent(count, END, **options).run("只查行数", resume_id=paused.run_id)
            self.assertIn("行数为 6", resumed.answer)
            self.assertEqual(resumed.evidence[0]["data"]["metric"]["filters"], {"状态": "已支付"})

    async def test_cli_export_and_locked_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "evidence.json"
            args = ["app", "--csv", str(ORDERS), "--mode", "general", "--filter", "状态=已支付",
                    "--verification", "rules", "--evidence-out", str(output), "前两组占比"]
            with patch("sys.argv", args), patch("app.__main__.ModelClient") as client, redirect_stdout(io.StringIO()):
                model = client.return_value.__aenter__.return_value
                model.chat.side_effect = [request("aggregate_csv", operation="sum_product", column="单价",
                                                  other="数量", group_by="区域"), SELECT, END]
                self.assertEqual(await main(), 0)
            content = output.read_text(encoding="utf-8")
            facts = json.loads(content)["facts"]
            self.assertEqual(facts[1]["data"]["source_id"], facts[0]["id"])
            self.assertEqual(facts[1]["data"]["filters"], {"状态": "已支付"})
            self.assertEqual(facts[1]["data"]["values"]["全部合计"], 444)
            self.assertNotIn("ranked", content)
            self.assertNotIn("A001", content)

    async def test_cli_general_is_opt_in(self):
        args = ["app", "--csv", str(ORDERS), "--mode", "general", "--jsonl", "按区域统计已支付金额"]
        stream = io.StringIO()
        with patch("sys.argv", args), patch("app.__main__.ModelClient") as client, redirect_stdout(stream):
            model = client.return_value.__aenter__.return_value
            model.chat.side_effect = [PROFILE, COMPUTE, END, decision("approve", 1)]
            self.assertEqual(await main(), 0)
        events = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(events[-1]["kind"], "run.completed")
        self.assertIn("华北 181", events[-1]["data"]["answer"])
