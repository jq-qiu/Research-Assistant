"""用合成订单检验自主选维度、补证、停止条件和口径隔离。"""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.olist.adaptive import adaptive_prompt, adaptive_registry, verify
from app.olist.experiments import Sample, requires_probe, sample_sql
from app.olist.rate_task import check_request
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.tools.base import ToolError
from tests.test_olist import APPROVED, SAMPLE, fixture
from tests.test_semantic import request


SPEC = dict(metric="取消率", direction="up", periods=["2018-01", "2018-02"], axes=["州", "买家类型"],
            sql="""SELECT substr(order_purchase_timestamp,1,7) AS period, o.order_id AS entity,
                order_status='canceled' AS hit, customer_state AS a,
                CASE WHEN o.customer_id='x' THEN '首批' ELSE '其他' END AS b
                FROM orders o JOIN customers c USING(customer_id)""")
GROUP = request("test_factor", sample_id=1, axis="a", hypothesis="mix")
PROBE = request("probe_driver", test_id=2)
DONE = {"content": "完成"}


class AdaptiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory()))
        orders = [SAMPLE["orders"].splitlines()[0]]
        for i, (period, buyer, status) in enumerate([
            ("01", "x", "delivered"), ("01", "x", "delivered"), ("01", "y", "canceled"),
            ("01", "y", "delivered"), ("02", "x", "canceled"), ("02", "x", "canceled"),
            ("02", "y", "delivered"), ("02", "y", "delivered")]):
            orders.append(f"k{i},{buyer},{status},2018-{period}-08,,")
        self.catalog = fixture(path / "data.db", orders="\n".join(orders),
                               customers="customer_id,customer_unique_id,customer_state\nx,u,O'B\ny,v,RJ")
        self.model = AsyncMock()
        self.events = []

    async def run_steps(self, spec, *replies, question=None, limit=12, turns=8):
        task = dict(spec, axis_columns=["customer_state", "customer_id"], hit_definition="取消率")
        query = request("compare_rate", sql=task.pop("sql"))
        if not question:
            question = "调查取消率" + ("上升" if spec["direction"] == "up" else "下降") + "，剔除重点组复查"
        plan = {"content": json.dumps({"decision": "approve", "task": task})}
        self.model.chat.side_effect = (plan, query, *replies)
        agent = Agent(self.model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog),
                      Budget(max_calls=limit, max_turns=turns))
        return await agent.run(question, on_event=self.events.append)

    async def test_hypothesis_refuted_then_another_axis_and_probe(self):
        other = request("test_factor", sample_id=1, axis="b", hypothesis="within")
        result = await self.run_steps(SPEC, GROUP, other, PROBE, DONE, APPROVED)
        self.assertEqual((result.status, result.calls), ("completed", 4), result.answer)
        self.assertIn("按州检验样本构成变化，结果为没有贡献", result.answer)
        self.assertIn("按买家类型检验组内比率变化，结果为与总变化同向", result.answer)
        self.assertIn("剔除 O'B 后趋势反转", result.answer)
        self.assertIn("O''B", result.evidence[-1]["data"]["sql"])
        self.assertIn("样本数 2 · 命中数 0", result.answer)
        self.assertEqual([e.data["fact_sources"] for e in self.events if e.kind == "verification.passed"],
                         [((1,), (2,), (3,), (4,))])
        facts = deepcopy(result.evidence)
        for index, col in ((0, 4), (1, 1), (3, 2)):
            broken = deepcopy(facts)
            broken[index]["data"]["rows"][0][col] += 1
            self.assertFalse(verify({"question": "调查取消率上升，剔除重点组复查"}, broken, set()).answer)

    def test_probe_intent_distinguishes_filter_negation_and_recheck(self):
        for question in ("不用剔除任何州", "不需要去掉重点组", "请勿剔除贡献最大的组", "不剔除最大组",
                         "不需要对重点组做剔除复查", "不要把贡献最大的州剔除",
                         "排除取消订单后分析已签收订单", "排除取消订单后查贡献最大的州", "剔除空值再找重点组"):
            self.assertFalse(requires_probe(question, question), question)
        for question in ("不考虑贡献最大的州，重新算一次", "请剔除贡献最大的州", "剔除同向净贡献最大的组",
                         "请帮我剔除掉贡献最大的州再复查", "把同向贡献最大的州剔除后再算一次",
                         "先筛除无效数据，再剔除这个贡献最大的组", "找到后去掉该组", "排除取消订单后，剔除重点组再算一次"):
            self.assertTrue(requires_probe(question), question)
        self.assertTrue(requires_probe("看看重点组以外的趋势", "重点组以外的趋势"))
        with self.assertRaises(ToolError):
            requires_probe("按州拆分", "去掉重点组")

    async def test_no_probe_on_negation_even_if_model_attempts_it(self):
        result = await self.run_steps(SPEC, GROUP, PROBE, DONE, APPROVED,
                                      question="调查取消率上升，不需要去掉重点组")
        self.assertEqual(result.status, "completed", result.answer)
        self.assertFalse(result.evidence[0]["data"]["probe_required"])
        self.assertEqual([e["name"] for e in result.evidence], ["compare_rate", "test_factor"])
        self.assertNotIn("剔除 O'B", result.answer)

    async def test_recheck_can_be_requested_without_exclusion_verb(self):
        compare = dict(SPEC, stop_when="major_within", probe_request="重点组以外的趋势")
        result = await self.run_steps(compare, GROUP, PROBE, DONE, APPROVED, question="调查取消率，请复核重点组以外的趋势")
        self.assertEqual(result.status, "completed", result.answer)
        self.assertIn("剔除 O'B 后趋势反转", result.answer)

    async def test_premature_delivery_must_collect_real_evidence(self):
        result = await self.run_steps(SPEC, DONE, GROUP, DONE, PROBE, DONE, APPROVED)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertEqual([e.data["code"] for e in self.events if e.kind == "verification.failed"],
                         ["missing_test", "missing_probe"])

    async def test_false_premise_stops_without_a_probe(self):
        result = await self.run_steps(dict(SPEC, direction="down"), APPROVED,
                                      question="取消率下降吗？如果成立，剔除最大组。")
        self.assertEqual((result.status, result.calls, result.turns), ("completed", 1, 3), result.answer)
        self.assertTrue(self.model.chat.call_args.kwargs["json_output"])
        self.assertIn("未出现预期的下降", result.answer)

    async def test_reverse_comparison_orders_summary_groups_probe_and_report_by_role(self):
        for direction, months, change, counts in [
            ("up", ["2018-01", "2018-02"], "+25.000", [2, 0, 2, 2]),
            ("down", ["2018-02", "2018-01"], "-25.000", [2, 2, 2, 0]),
        ]:
            base, target = months
            question = f"{target}比{base}的取消率，按州检验，剔除重点组复查"
            result = await self.run_steps(dict(SPEC, periods=months, direction=direction),
                                          GROUP, PROBE, DONE, APPROVED, question=question)
            self.assertEqual(result.status, "completed", result.answer)
            self.assertIn(f"{target} 比 {base}，取消率变化 {change}", result.answer)
            summary, groups, probe = (e["data"] for e in result.evidence)
            self.assertEqual(summary["comparison"], {"baseline": base, "target": target, "lag": None})
            self.assertEqual(groups["rows"][0][1:], counts)
            for data in (summary, probe):
                self.assertEqual([r[0] for r in data["rows"]], months)
            self.assertIn("剔除 O'B 后趋势反转", result.answer)
            summary["comparison"]["target"] = base
            self.assertFalse(verify({"question": question}, result.evidence, set()).answer)

    def test_month_roles_and_relative_offsets(self):
        for question, base, target in [
            ("2018年6月比2018年7月", "2018-07", "2018-06"),
            ("与2018年7月相比，2018年6月", "2018-07", "2018-06"),
            ("从2018年7月到2018年6月", "2018-07", "2018-06"),
            ("比较2018年7月和6月", "2018-06", "2018-07"),
            ("2018年7月同比", "2017-07", "2018-07"),
            ("2018年1月环比", "2017-12", "2018-01"),
        ]:
            with self.subTest(question=question):
                check_request(Sample(**dict(SPEC, periods=[base, target])), question)
                with self.assertRaises(ToolError):
                    check_request(Sample(**dict(SPEC, periods=[target, base])), question)
        for question in ("2018年2月同比", "2018年3月环比", "2018年1月和2月和3月"):
            with self.subTest(question=question), self.assertRaises(ToolError):
                check_request(Sample(**SPEC), question)

    async def test_wrong_year_over_year_plan_cannot_run_sql(self):
        task = dict(SPEC, axis_columns=["customer_state", "customer_id"], hit_definition="取消率")
        del task["sql"]
        self.model.chat.return_value = {"content": json.dumps({"decision": "approve", "task": task})}
        agent = Agent(self.model, adaptive_registry(self.catalog), adaptive_prompt(self.catalog))
        result = await agent.run("2018年2月同比取消率上升吗，按州检验")
        self.assertEqual((result.reason, result.calls), ("invalid_plan", 0))
        for call in self.model.chat.await_args_list:
            self.assertEqual(json.loads(call.args[0][1]["content"])["required_periods"], ["2017-02", "2018-02"])

    async def test_explicit_reverse_roles_are_supplied_before_planning(self):
        result = await self.run_steps(dict(SPEC, periods=["2018-02", "2018-01"]), APPROVED,
                                      question="2018年1月比2018年2月取消率上升吗？")
        self.assertEqual(result.status, "completed")
        payload = json.loads(self.model.chat.await_args_list[0].args[0][1]["content"])
        self.assertEqual(payload["required_periods"], ["2018-02", "2018-01"])

    async def test_duplicate_entities_and_invalid_flags_cannot_reach_report(self):
        for sql in (SPEC["sql"].replace("o.order_id", "o.customer_id"),
                    SPEC["sql"].replace("order_status='canceled'", "2")):
            result = await self.run_steps(dict(SPEC, sql=sql), DONE)
            self.assertFalse(result.evidence)
            self.assertEqual(result.status, "failed")
        result = await self.run_steps(SPEC, DONE, question="比较2018年2月和3月的取消率")
        self.assertFalse(result.evidence)

    async def test_replacement_invalidates_previous_tests(self):
        new = request("compare_rate", sql=SPEC["sql"] + " ORDER BY entity")
        result = await self.run_steps(SPEC, GROUP, new, PROBE,
                                      request("test_factor", sample_id=3, axis="a", hypothesis="within"),
                                      request("probe_driver", test_id=4), APPROVED)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertEqual(result.turns, 8)
        self.assertTrue(self.model.chat.call_args.kwargs["json_output"])
        self.assertIn("[3]", result.answer)
        self.assertNotIn("[1]", result.answer)
        self.assertEqual([e.data["code"] for e in self.events if e.kind == "tool.failed"], ["missing_evidence"])

    async def test_limits_cannot_be_bypassed_by_extra_probe(self):
        result = await self.run_steps(SPEC, GROUP, PROBE, limit=2)
        self.assertEqual((result.status, result.reason, result.calls), ("stopped", "call_limit", 2))

    async def test_explicit_threshold_submits_but_does_not_skip_required_probe(self):
        compare = dict(SPEC, stop_when="major_either")
        result = await self.run_steps(compare, GROUP, APPROVED, question="调查取消率，找到主要的组内因素就停止")
        self.assertEqual((result.status, result.calls, result.turns), ("completed", 2, 4))
        self.assertIn("组内变化达到主要因素判据", result.answer)
        result = await self.run_steps(compare, GROUP, PROBE, DONE, APPROVED)
        self.assertEqual((result.status, result.calls), ("completed", 3))

    async def test_weak_factor_must_not_end_early(self):
        compare = dict(SPEC, stop_when="major_mix")
        other = request("test_factor", sample_id=1, axis="b", hypothesis="mix")
        result = await self.run_steps(compare, GROUP, DONE, other, DONE, APPROVED, question="调查取消率，寻找起主要作用的构成因素")
        self.assertEqual(result.status, "completed", result.answer)
        self.assertIn("样本构成未达到主要因素判据", result.answer)
        self.assertIn("missing_alternative", [e.data["code"] for e in self.events if e.kind == "verification.failed"])

    async def test_malformed_review_is_retried_once_only_with_budget(self):
        malformed = {"content": "{}"}
        summary = dict(SPEC, direction="down")
        result = await self.run_steps(summary, malformed, APPROVED)
        self.assertEqual((result.status, result.turns, result.calls), ("completed", 4, 1))
        self.assertEqual(sum(e.kind == "verification.retry" for e in self.events), 1)
        for turns in (3, 4, 8):
            result = await self.run_steps(summary, malformed, malformed, turns=turns)
            self.assertEqual((result.reason, result.turns), ("invalid_verdict", min(turns, 4)))
        clarification = {"content": '{"decision":"clarify","feedback":"请明确范围"}'}
        result = await self.run_steps(summary, clarification)
        self.assertEqual((result.status, result.turns), ("needs_input", 3))

    async def test_unsubstantiated_rejection_only_rechecks_existing_evidence(self):
        summary = dict(SPEC, direction="down")
        for invalid, code in [
            ({"decision": "retry", "feedback": "再查一下"}, "missing_target"),
            ({"decision": "retry", "field": "hit", "feedback": "检查状态", "evidence_id": 99}, "missing_target"),
            ({"decision": "retry", "field": "hit", "evidence_id": 1}, "missing_reason"),
            ({"decision": "approve", "field": "axis"}, "contradictory_verdict"),
        ]:
            with self.subTest(invalid=invalid):
                result = await self.run_steps(summary, {"content": json.dumps(invalid)}, APPROVED)
                self.assertEqual((result.status, result.calls, result.turns), ("completed", 1, 4))
                retries = [e.data["code"] for e in self.events if e.kind == "verification.retry"]
                self.assertEqual(retries[-1], code)
                first, second = self.model.chat.call_args_list[-2:]
                self.assertEqual(first.args[0][1], second.args[0][1])
                self.assertNotEqual(first.args[0][0], second.args[0][0])

    async def test_specific_rejection_needs_a_new_query_and_new_approval(self):
        summary = dict(SPEC, direction="down")
        reject = {"content": json.dumps({"decision": "retry", "field": "hit", "evidence_id": 1,
                                         "feedback": "请核对取消状态取值"})}
        corrected = request("compare_rate", sql=SPEC["sql"].replace(
            "order_status='canceled'", "CASE WHEN order_status='canceled' THEN 1 ELSE 0 END"))
        result = await self.run_steps(summary, reject, corrected, APPROVED)
        self.assertEqual((result.status, result.calls, result.turns), ("completed", 2, 5))
        self.assertIn("[2]", result.answer)
        self.assertNotIn("[1]", result.answer)
        self.assertIn("证据 [1] 的 hit", self.model.chat.call_args_list[-2].args[0][-1]["content"])
        self.assertFalse(any(e.kind == "verification.retry" for e in self.events))
        repeated = await self.run_steps(summary, reject, request("compare_rate", sql=SPEC["sql"]))
        self.assertEqual((repeated.status, repeated.reason), ("stopped", "repeated_batch"))

    def test_sample_shape_and_identity(self):
        for sql in (SPEC["sql"] + " LIMIT 3", SPEC["sql"] + "; DELETE FROM orders",
                    SPEC["sql"].replace("customer_state AS a", "o.customer_id AS a"),
                    SPEC["sql"].replace(" AS hit", " AS mistake")):
            with self.assertRaises(ToolError):
                sample_sql(Sample(**dict(SPEC, sql=sql)), self.catalog)

    def test_shape_error_distinguishes_alias_count_and_limit_from_month_filters(self):
        sql = SPEC["sql"] + " WHERE substr(order_purchase_timestamp,1,7) IN ('2018-01','2018-02')"
        self.assertIn("WHERE", sample_sql(Sample(**dict(SPEC, sql=sql)), self.catalog))
        for invalid, hint in [(dict(sql=sql.replace(" AS entity", " AS id")), "第 2 列别名应为 entity"),
                              (dict(sql=sql, axes=["州"]), "实际 5 列，要求 4 列"),
                              (dict(sql=sql + " LIMIT 5"), "移除 LIMIT")]:
            with self.assertRaisesRegex(ToolError, hint):
                sample_sql(Sample(**(SPEC | invalid)), self.catalog)
