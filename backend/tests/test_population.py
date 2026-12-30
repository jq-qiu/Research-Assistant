"""核对分母的集合、统计范围及在真实调查过程中的纠错行为。"""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from app.olist.adaptive import adaptive_prompt, adaptive_registry, verify
from app.olist.experiments import Sample, experiment_tools
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.tools.base import EvidenceContext, NeedsInput, ToolError
from app.tools.registry import RepairablePlan
from tests.test_olist import APPROVED, SAMPLE, fixture
from tests.test_semantic import request

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from adaptive_cases import CASES, ddl
from check_unseen_db import build


PRINT = next(c for c in CASES if c.key == "多次事件")
JOB = dict(metric="返工率", direction="down", periods=["2024-11", "2024-12"], axes=["印刷类型"])
PLAN = {"content": json.dumps({"decision": "approve", "task": dict(
    JOB, metric="返工工单占比", axis_columns=["style"], hit_definition="有任意一次返工就算命中")})}
SAMPLES = """SELECT j.finished_month AS period, j.job_id AS entity, MAX(COALESCE(r.redone,0)) AS hit,
                    j.style AS a FROM job j LEFT JOIN redo r ON j.job_id=r.job_id
             GROUP BY j.finished_month,j.job_id,j.style"""
ONLY_HITS = SAMPLES.replace("LEFT JOIN", "INNER JOIN")


class PopulationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.catalog = build(self.folder, "jobs", ddl("printing"))

    async def compare(self, sql, catalog=None, **options):
        compare = experiment_tools(catalog or self.catalog)[0]
        spec = Sample(**dict(JOB, sql=sql, **options))
        return await compare.handler(spec, EvidenceContext("", ()))

    async def test_exclusion_and_equal_count_substitution_are_both_rejected(self):
        with self.assertRaisesRegex(ToolError, "应有 29，实际 12，匹配 12"):
            await self.compare(ONLY_HITS)
        with self.assertRaisesRegex(ToolError, "应有 29，实际 29，匹配 28"):
            await self.compare(SAMPLES.replace("j.job_id AS entity", "CASE WHEN j.job_id=1 THEN 30 ELSE j.job_id END AS entity"))
        with self.assertRaisesRegex(ToolError, "未知的分母"):
            await self.compare(SAMPLES, population="redo")

    async def test_numeric_boundary_matches_user_text_and_not_sql_comments(self):
        cat = build(self.folder, "parcels", ddl("locker"))
        compare = experiment_tools(cat)[0]

        async def check(expression, question="超时包裹占比上升了吗？每件停留严格超过48小时才命中。"):
            sql = ("SELECT deposited_month AS period, p.parcel_id AS entity, "
                   f"{expression} AS hit, depot AS a FROM parcel p JOIN dwell d USING(parcel_id) /* hours>48 */")
            task = Sample(metric="超时包裹占比", direction="up", periods=["2025-03", "2025-04"],
                          axes=["仓库"], sql=sql)
            return await compare.handler(task, EvidenceContext(question, ()))

        with patch("app.olist.experiments.execute_sql") as run:
            for expression in ("d.hours >= 48", "d.hours > 47", "d.hours < 48", "49 > 48",
                               "CASE WHEN d.hours > 48 THEN 0 ELSE 1 END",
                               "CASE WHEN d.hours > 48 OR d.hours = 48 THEN 1 ELSE 0 END"):
                with self.subTest(expression=expression), self.assertRaisesRegex(ToolError, "> 48"):
                    await check(expression)
            run.assert_not_called()
        for expression in ("d.hours>48", "CASE WHEN 48.0 < d.hours THEN 1 ELSE 0 END"):
            output = await check(expression)
            self.assertEqual([r[2] for r in output.data["rows"]], [6, 11])
        output = await check("d.hours >= 48", "至少48小时才命中")
        self.assertEqual([r[2] for r in output.data["rows"]], [30, 36])

    async def test_incomplete_join_never_becomes_evidence_and_can_be_corrected(self):
        model = AsyncMock()
        model.chat.side_effect = [
            PLAN,
            request("compare_rate", sql=ONLY_HITS),
            request("compare_rate", sql=SAMPLES),
            request("test_factor", sample_id=1, axis="a", hypothesis="within"),
            request("probe_driver", test_id=2), APPROVED,
        ]
        agent = Agent(model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog))
        result = await agent.run(PRINT.question)
        self.assertEqual((result.status, result.calls, len(result.evidence)), ("completed", 4, 3), result.answer)
        self.assertEqual(result.turns, 6)
        self.assertTrue(model.chat.call_args.kwargs["json_output"])
        rows = result.evidence[0]["data"]["rows"]
        self.assertEqual([r[1:] for r in rows], [[29, 12, "无", 29, 29, 29, 29], [29, 5, "无", 29, 29, 29, 29]])
        self.assertIn("变化 -24.138 个百分点", result.answer)
        rows[0][-1] -= 1
        self.assertFalse(verify({"question": PRINT.question}, result.evidence, set()).answer)

    async def test_single_axis_probe_still_requires_approval(self):
        model = AsyncMock()
        model.chat.side_effect = [
            PLAN,
            request("compare_rate", sql=SAMPLES),
            request("test_factor", sample_id=1, axis="a", hypothesis="within"),
            request("probe_driver", test_id=2),
            {"content": '{"decision":"clarify","feedback":"请明确返工范围"}'},
        ]
        agent = Agent(model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog))
        result = await agent.run(PRINT.question)
        self.assertEqual((result.status, result.turns, result.calls), ("needs_input", 5, 3))
        self.assertEqual(result.answer, "请明确返工范围")

    async def test_monthly_key_is_independent_of_table_and_column_names(self):
        cat = build(self.folder, "example", """CREATE TABLE changes(ref TEXT PRIMARY KEY, posted_month TEXT, team TEXT);
            INSERT INTO changes VALUES ('a','2024-11','甲'), ('b','2024-12','乙');""")
        sql = "SELECT posted_month AS period, ref AS entity, 0 AS hit, team AS a FROM changes"
        result = await self.compare(sql, cat)
        self.assertEqual([r[-2:] for r in result.data["rows"]], [[1, 1], [1, 1]])
        ambiguous = build(self.folder, "ambiguous", """CREATE TABLE x(id TEXT PRIMARY KEY, month TEXT);
            CREATE TABLE y(id TEXT PRIMARY KEY, month TEXT);""")
        with self.assertRaises(NeedsInput):
            await self.compare(sql, ambiguous)

    async def test_placeholder_group_is_denied_before_sql_and_model_can_clarify(self):
        with patch("app.olist.experiments.execute_sql") as run:
            for value in ("1", "'未知'", "NULL", "COALESCE(NULL,'未提供')"):
                with self.assertRaisesRegex(ToolError, "真实字段"):
                    await self.compare(SAMPLES.replace("j.style AS a", f"{value} AS a"))
            model = AsyncMock()
            model.chat.side_effect = [
                {"content": json.dumps({"decision": "approve", "task": dict(
                    JOB, axes=["客户级别"], axis_columns=["style"], hit_definition="返工率")})},
                request("compare_rate", sql=SAMPLES.replace("j.style AS a", "1 AS a")),
                request("clarify_analysis", question="缺少客户级别字段，请补充对应列。"),
            ]
            agent = Agent(model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog))
            result = await agent.run("按客户级别分析返工率是否下降")
            self.assertEqual(result.status, "needs_input")
            self.assertFalse(result.evidence)
            self.assertIn("客户级别", result.answer)
            run.assert_not_called()

    async def test_missing_dimension_stops_at_field_check_before_dispatch(self):
        model = AsyncMock()
        model.chat.return_value = {"content": '{"decision":"clarify","feedback":"请提供客户级别字段"}'}
        agent = Agent(model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog))
        result = await agent.run("按客户级别分析返工率是否下降")
        self.assertEqual((result.status, result.calls, result.turns), ("needs_input", 0, 1))
        self.assertEqual(model.chat.call_args.kwargs["tools"], [])
        self.assertIn("客户级别", result.answer)
        self.assertFalse(result.evidence)
        self.assertIsNone(adaptive_registry(self.catalog, semantic_review=False).planner)

    async def test_fixed_task_cannot_be_overwritten_or_bound_to_the_wrong_column(self):
        model = AsyncMock()
        model.chat.side_effect = [
            PLAN, request("compare_rate", sql=SAMPLES, direction="up"),
            request("compare_rate", sql=SAMPLES.replace("j.style AS a", "j.shift AS a")),
            request("compare_rate", sql=SAMPLES),
            request("test_factor", sample_id=1, axis="a", hypothesis="within"),
            request("probe_driver", test_id=2), APPROVED,
        ]
        events = []
        agent = Agent(model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog))
        result = await agent.run(PRINT.question, on_event=events.append)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertEqual([e.data["code"] for e in events if e.kind == "tool.failed"],
                         ["invalid_arguments", "bad_request"])
        self.assertEqual(result.evidence[0]["arguments"]["direction"], "down")
        self.assertEqual(result.evidence[0]["arguments"]["axis_columns"], ["style"])
        locked = json.loads(model.chat.call_args.args[0][1]["content"])["task"]
        self.assertEqual(locked["axes"], ["印刷类型"])
        scope = {"question": PRINT.question, "inputs": {"compare_rate": locked}}
        self.assertTrue(verify(scope, result.evidence, set()).answer)
        result.evidence[0]["arguments"]["metric"] = "留存率"
        self.assertEqual(verify(scope, result.evidence, set()).code, "task_mismatch")

    async def test_reject_wrong_task_before_query(self):
        for change in (dict(direction="up"), dict(metric="买家留存率"), dict(axis_columns=["absent"])):
            model = AsyncMock()
            response = json.loads(PLAN["content"])
            response["task"].update(change)
            model.chat.return_value = {"content": json.dumps(response)}
            agent = Agent(model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog))
            result = await agent.run(PRINT.question)
            self.assertIn(result.status, ("failed", "needs_input"))
            self.assertEqual(result.calls, 0)
            self.assertEqual(result.turns, 1 if "axis_columns" in change else 2)

    async def test_invalid_plan_retry_prompt_carries_validation_detail(self):
        # 结构校验失败时把字段位置与约束带给重试，避免模型原样重复同一份非法 JSON。
        plan = adaptive_registry(self.catalog).planner
        response = json.loads(PLAN["content"])
        response["task"].update(axes=[], axis_columns=[])
        ask = AsyncMock(return_value=json.dumps(response))
        with self.assertRaises(RepairablePlan) as caught:
            await plan(PRINT.question, [], {}, ask)
        self.assertEqual(caught.exception.code, "invalid_task")
        self.assertIn("task.axes", caught.exception.detail)
        ask = AsyncMock(return_value=json.dumps(json.loads(PLAN["content"])))
        scope = await plan(PRINT.question, [], {"plan_error": "invalid_task",
                                                "plan_detail": caught.exception.detail}, ask)
        self.assertEqual(scope["inputs"]["compare_rate"]["axes"], ["印刷类型"])
        prompt = ask.call_args.args[0][0]["content"]
        self.assertIn("未通过结构校验", prompt)

    async def test_plan_retry_keeps_user_request_and_executes_only_after_repair(self):
        question = PRINT.question + "先检验印刷类型，还可以查班次，请根据结果决定。"
        corrected = json.loads(PLAN["content"])
        corrected["task"].update(axes=["印刷类型", "班次"], axis_columns=["style", "shift"])
        model, events = AsyncMock(), []
        model.chat.side_effect = [
            PLAN, {"content": json.dumps(corrected)},
            request("compare_rate", sql=SAMPLES.replace("j.style AS a", "j.style AS a,j.shift AS b")),
            request("test_factor", sample_id=1, axis="a", hypothesis="within"),
            request("probe_driver", test_id=2), {"content": "完成"}, APPROVED,
        ]
        agent = Agent(model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog))
        result = await agent.run(question, on_event=events.append)
        self.assertEqual((result.status, result.calls, result.turns), ("completed", 3, 7), result.answer)
        self.assertEqual([e.data["code"] for e in events if e.kind == "plan.retry"], ["missing_alternative"])
        self.assertEqual(result.evidence[0]["arguments"]["axis_columns"], ["style", "shift"])
        retry = model.chat.call_args_list[1].args[0]
        self.assertIn("两个候选", retry[0]["content"])
        self.assertEqual(json.loads(retry[1]["content"])["question"], question)

    async def test_invalid_plan_retry_needs_budget_and_cannot_run_forever(self):
        for limit, turns in ((1, 1), (2, 1), (3, 2), (8, 2)):
            model = AsyncMock()
            model.chat.return_value = {"content": "无效的任务"}
            agent = Agent(model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog),
                          Budget(max_turns=limit))
            result = await agent.run(PRINT.question)
            self.assertEqual((result.reason, result.calls, result.turns), ("invalid_plan", 0, turns))

    async def test_deduplication_is_not_an_alternative_and_no_early_stop_is_respected(self):
        question = PRINT.question + "先按工单去重，再按印刷类型检验。即使找到主要构成因素也不要提前停止。"
        response = json.loads(PLAN["content"])
        response["task"]["stop_when"] = "major_mix"
        plan = adaptive_registry(self.catalog).planner
        scope = await plan(question, [], {}, AsyncMock(return_value=json.dumps(response)))
        task = scope["inputs"]["compare_rate"]
        self.assertEqual((task["axes"], task["stop_when"]), (["印刷类型"], "model"))

    async def test_explicit_choice_binds_one_label_to_one_column(self):
        plan = adaptive_registry(self.catalog).planner
        question = next(c.question for c in CASES if c.key == "自主选择")
        response = json.loads(PLAN["content"])
        response["task"].update(axes=["印刷类型", "班次"], axis_columns=["style", "shift"])
        scope = await plan(question, [], {}, AsyncMock(return_value=json.dumps(response)))
        task = scope["inputs"]["compare_rate"]
        self.assertEqual((task["axes"], task["axis_columns"]), (["印刷类型"], ["style"]))
        other = await plan(PRINT.question + "请从班次或印刷类型中任选一个。", [], {},
                           AsyncMock(return_value=json.dumps(response)))
        self.assertEqual(other["inputs"]["compare_rate"]["axis_columns"], ["style"])
        for name in ("班次或印刷类型", "用户类型"):
            response["task"].update(axes=[name], axis_columns=["shift"])
            with self.subTest(name=name), self.assertRaisesRegex(RepairablePlan, "ambiguous_choice"):
                await plan(question, [], {}, AsyncMock(return_value=json.dumps(response)))

    async def test_month_is_not_a_group_and_largest_is_not_a_stopping_threshold(self):
        plan = adaptive_registry(self.catalog).planner
        response = json.loads(PLAN["content"])
        response["task"].update(axes=["完工月", "印刷类型"], axis_columns=["finished_month", "style"],
                                metric="按完工月统计的返工工单占比", stop_when="major_within")
        ask = AsyncMock(return_value=json.dumps(response))
        scope = await plan(PRINT.question, [], {}, ask)
        self.assertEqual(scope["inputs"]["compare_rate"]["axes"], ["印刷类型"])
        self.assertEqual(scope["inputs"]["compare_rate"]["axis_columns"], ["style"])
        self.assertEqual(scope["inputs"]["compare_rate"]["metric"], "返工工单占比")
        self.assertEqual(scope["inputs"]["compare_rate"]["stop_when"], "model")
        response["task"].update(axes=["完工月"], axis_columns=["finished_month"])
        ask.return_value = json.dumps(response)
        with self.assertRaisesRegex(RepairablePlan, "time_axis"):
            await plan(PRINT.question, [], {}, ask)
        with self.assertRaises(NeedsInput):
            await plan(PRINT.question, [], {"plan_error": "time_axis"}, ask)

    async def test_repair_time_only_axis_before_execution(self):
        response = json.loads(PLAN["content"])
        response["task"].update(axes=["完工月"], axis_columns=["finished_month"])
        model = AsyncMock()
        model.chat.side_effect = [
            {"content": json.dumps(response)}, PLAN, request("compare_rate", sql=SAMPLES),
            request("test_factor", sample_id=1, axis="a", hypothesis="within"),
            request("probe_driver", test_id=2), APPROVED,
        ]
        events = []
        result = await Agent(model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog)).run(
            PRINT.question, on_event=events.append)
        self.assertEqual((result.status, result.calls), ("completed", 3), result.answer)
        self.assertEqual([e.data["code"] for e in events if e.kind == "plan.retry"], ["time_axis"])
        self.assertEqual(result.evidence[0]["arguments"]["axis_columns"], ["style"])

    async def test_orders_use_business_scope_instead_of_all_rows(self):
        orders = SAMPLE["orders"] + "\nc,x,delivered,2018-08-15,,\nd,x,delivered,2018-08-16,,"
        items = SAMPLE["order_items"] + "\nc,1,p,s,1.01,0.10"
        catalog = fixture(self.folder / "olist.db", orders=orders, order_items=items)
        sql = """SELECT substr(o.order_purchase_timestamp,1,7) AS period, o.order_id AS entity,
                        t.items>1 AS hit, o.order_status AS a
                 FROM orders o JOIN order_totals t USING(order_id)
                 WHERE o.order_status='delivered' AND t.items>0"""
        options = dict(periods=["2018-07", "2018-08"], metric="多件占比", axes=["状态"])
        result = await self.compare(sql, catalog, population="delivered_items", **options)
        self.assertEqual([r[1:3] for r in result.data["rows"]], [[1, 1], [1, 0]])
        with self.assertRaisesRegex(ToolError, "应有 2，实际 1"):
            await self.compare(sql, catalog, population="delivered", **options)
        with self.assertRaisesRegex(ToolError, "应有 3，实际 1"):
            await self.compare(sql, catalog, **options)

class DeclaredPopulationTests(unittest.TestCase):
    def test_second_business_can_declare_custom_population_in_data(self):
        # C2：第二个业务可在库里用 populations 表登记自定义分母（如「已关闭工单」），
        # 不必在 Python 里手写 Population。
        import sys
        from pathlib import Path as _Path
        from tempfile import TemporaryDirectory
        sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "evals"))
        from check_unseen_db import build

        ddl = """CREATE TABLE tickets(ticket_id INTEGER PRIMARY KEY, month TEXT, team TEXT, state TEXT);
        INSERT INTO tickets VALUES (1,'2025-01','A','closed'),(2,'2025-01','A','open'),
                                   (3,'2025-02','A','closed'),(4,'2025-02','A','closed');
        CREATE TABLE populations(name TEXT, definition TEXT, condition TEXT);
        INSERT INTO populations VALUES ('closed','已关闭工单','state=' || char(39) || 'closed' || char(39));"""
        with TemporaryDirectory() as directory:
            catalog = build(_Path(directory), "tickets", ddl)
            self.assertIn("closed", catalog.populations)
            population = catalog.populations["closed"]
            self.assertIn("closed", population.condition)
            self.assertEqual(population.month, '"month"')
            self.assertEqual(population.entity, '"ticket_id"')

    def test_bad_declared_condition_is_rejected(self):
        import sys
        from pathlib import Path as _Path
        from tempfile import TemporaryDirectory
        sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "evals"))
        from check_unseen_db import build

        ddl = """CREATE TABLE tickets(ticket_id INTEGER PRIMARY KEY, month TEXT, team TEXT, state TEXT);
        INSERT INTO tickets VALUES (1,'2025-01','A','closed');
        CREATE TABLE populations(name TEXT, definition TEXT, condition TEXT);
        INSERT INTO populations VALUES ('bad','坏条件','no_such_column=1');"""
        with TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                build(_Path(directory), "tickets-bad", ddl)

