"""用合成订单检验自主选维度、补证、停止条件和口径隔离。"""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from app.olist.adaptive import adaptive_prompt, adaptive_registry, verify
from app.olist.experiments import Sample, requires_probe, sample_sql
from app.olist.rate_task import check_request, probe_target_index
from app.olist.rate_task import RateTask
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
STATES = ("O'B", "RJ", "SP")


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

    def test_planner_declared_order_fills_unrecognized_phrasing(self):
        from app.olist.rate_task import factor_path
        axes = ["买家州", "下单星期"]
        # 正则不认的口语句式：规划器声明可补位。
        self.assertEqual(factor_path("地区和星期都看看", axes, "model", "both").order, "both")
        self.assertEqual(factor_path("先地区后星期", axes, "model", "first").order, "first")
        # 正则明确识别时，规划器声明不能推翻。
        self.assertEqual(factor_path("先查买家州，解释不了再查下单星期", axes, "model", "both").order, "first")

    def test_investigation_order_is_kept_in_bound_task(self):
        task = {k: v for k, v in SPEC.items() if k != "sql"}
        self.assertIsNone(RateTask.model_validate(task).investigation_order)
        self.assertEqual(RateTask.model_validate({**task, "investigation_order": "both"}).investigation_order, "both")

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

    async def test_wrong_probe_target_is_rejected(self):
        result = await self.run_steps(SPEC, GROUP, PROBE, DONE, APPROVED)
        self.assertEqual(result.status, "completed", result.answer)
        # 模拟“用户指定复查 b，但证据是对 a 的复查”：任务与样本都声明 b，probe 仍是 a。
        facts = deepcopy(result.evidence)
        for item in facts:
            if item["name"] == "compare_rate":
                item["arguments"]["probe_target"] = "b"
        scope = {"question": "调查取消率上升，剔除重点组复查",
                 "inputs": {"compare_rate": {"probe_target": "b"}},
                 "factor_path": facts[0]["data"]["factor_path"]}
        review = verify(scope, facts, set())
        self.assertFalse(review.answer)
        self.assertIn(review.code, {"invalid_sample", "inconsistent_experiment"})
        self.assertIn("复查的不是用户指定的分组", review.clarification or review.feedback)

    def test_probe_target_beyond_remaining_axes_is_cleared(self):
        from app.olist.rate_task import bind_task
        # 规划器声明 probe_target=b，但裁剪后只剩单维度 → b 不可满足，必须置空。
        task = RateTask.model_validate(dict(
            metric="取消率", direction="up", periods=["2018-01", "2018-02"], population="all",
            axes=["州"], axis_columns=["customer_state"], hit_definition="取消率",
            probe_request="剔除贡献最大的州复查", probe_target="b"))
        bound = bind_task(task, "调查取消率上升，按州分组，剔除贡献最大的州复查", self.catalog)
        self.assertEqual(bound["axes"], ["州"])
        self.assertIsNone(bound["probe_target"])

    def test_probe_target_points_to_kept_axis_after_trimming(self):
        from app.olist.rate_task import bind_task
        # 复查对象是被裁掉的时间维度时，binding 后必须为 None，而不是指向剩下的「州」。
        task = RateTask.model_validate(dict(
            metric="取消率", direction="up", periods=["2018-01", "2018-02"], population="all",
            axes=["月份", "州"], axis_columns=["order_purchase_timestamp", "customer_state"],
            hit_definition="取消率", probe_request="剔除贡献最大的月份复查"))
        bound = bind_task(task, "按月份和州调查，剔除贡献最大的月份复查", self.catalog)
        self.assertEqual(bound["axes"], ["州"])
        self.assertIsNone(bound["probe_target"])
        # 复查对象是保留下来的维度时，位置必须换算正确。
        task2 = RateTask.model_validate(dict(
            metric="取消率", direction="up", periods=["2018-01", "2018-02"], population="all",
            axes=["州", "星期"], axis_columns=["customer_state", "order_purchase_timestamp"],
            hit_definition="取消率", probe_request="剔除贡献最大的州复查"))
        bound2 = bind_task(task2, "按州和星期调查，剔除贡献最大的州复查", self.catalog)
        self.assertEqual(bound2["axes"], ["州"])
        self.assertEqual(bound2["probe_target"], "a")

    def test_probe_target_index_only_picks_explicit_object(self):
        axes = ["买家州", "下单星期"]
        self.assertEqual(probe_target_index("剔除贡献最大的买家州复查", axes), "a")
        self.assertEqual(probe_target_index("只看买家州，最后剔除贡献最大的下单星期复查", axes), "b")
        self.assertIsNone(probe_target_index("剔除重点组复查", axes))
        self.assertIsNone(probe_target_index("按买家州调查，再看下单星期", axes))
        self.assertIsNone(probe_target_index("不谈分组", axes))

    def test_explicit_probe_target_field_is_respected(self):
        task = {k: v for k, v in SPEC.items() if k != "sql"}
        task["probe_target"] = "b"
        self.assertEqual(RateTask.model_validate(task).probe_target, "b")
        self.assertIsNone(RateTask.model_validate({k: v for k, v in SPEC.items() if k != "sql"}).probe_target)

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

    def test_conflicting_filters_are_rejected_before_query(self):
        from app.olist.rate_task import constraint_conflict
        task = RateTask.model_validate({k: v for k, v in SPEC.items() if k != "sql"})
        for question in ("只看SP州，取消地区筛选", "取消地区筛选，只看SP州"):
            with self.subTest(question=question), self.assertRaises(ToolError):
                constraint_conflict(task, question)
        for question in ("只看SP州", "取消地区筛选", "只看SP州，看月份变化"):
            with self.subTest(question=question):
                self.assertEqual(constraint_conflict(task, question), "")
        # order_count 只处理允许的数值门槛；筛选冲突应在这里暴露。
        with self.assertRaises(ToolError):
            check_request(task, "只看SP州，取消地区筛选")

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

    def test_sample_key_ignores_formatting_but_not_definition(self):
        from app.olist.experiments import Sample, sample_key
        base = Sample(**SPEC)
        reformatted = Sample(**{**SPEC, "sql": SPEC["sql"].replace("\n", "\n   ") + "  \n"})
        self.assertEqual(sample_key(base), sample_key(reformatted))
        self.assertNotEqual(sample_key(base), sample_key(Sample(**{**SPEC, "periods": ["2018-01", "2018-03"]})))
        self.assertNotEqual(sample_key(base), sample_key(Sample(**{**SPEC, "sql": SPEC["sql"] + " ORDER BY entity"})))

    async def test_evidence_carries_sample_key_and_parent_links(self):
        result = await self.run_steps(SPEC, GROUP, PROBE, DONE, APPROVED)
        self.assertEqual(result.status, "completed", result.answer)
        sample = next(e for e in result.evidence if e["name"] == "compare_rate")
        test = next(e for e in result.evidence if e["name"] == "test_factor")
        probe = next(e for e in result.evidence if e["name"] == "probe_driver")
        self.assertTrue(sample["data"]["sample_key"])
        self.assertEqual(test["data"]["sample_key"], sample["data"]["sample_key"])
        self.assertEqual(test["data"]["parent_id"], 1)
        self.assertEqual(test["data"]["dimension_id"], "a")
        self.assertEqual(probe["data"]["parent_id"], 2)
        self.assertEqual(probe["data"]["dimension_id"], "a")

    async def test_same_definition_requery_does_not_break_verification(self):
        # 同一口径重复 compare_rate（仅空白差异）：sample_key 相同，仍应完整交付。
        again = request("compare_rate", sql=SPEC["sql"].replace("FROM orders o", "FROM  orders o"))
        result = await self.run_steps(SPEC, GROUP, again, PROBE, DONE, APPROVED)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertIn("剔除 O'B 后趋势反转", result.answer)
        self.assertEqual([e["name"] for e in result.evidence],
                         ["compare_rate", "test_factor", "compare_rate", "probe_driver"])

    async def test_different_definition_still_invalidates(self):
        new = request("compare_rate", sql=SPEC["sql"] + " ORDER BY entity")
        result = await self.run_steps(SPEC, GROUP, new, PROBE, DONE, APPROVED)
        self.assertEqual(result.status, "failed")
        self.assertIn("missing_evidence", [e.data["code"] for e in self.events if e.kind == "tool.failed"])

    async def test_rules_only_mode_without_planner_completes(self):
        from app.olist.adaptive import adaptive_prompt, adaptive_registry
        from app.runtime.agent import Agent
        args = dict(sql=SPEC["sql"], metric="取消率", direction="up", periods=["2018-01", "2018-02"],
                    population="all", axes=["州", "买家类型"],
                    axis_columns=["customer_state", "customer_id"],
                    hit_definition="取消率", probe_request="")
        model = AsyncMock()
        model.chat.side_effect = [request("compare_rate", **args),
                                  request("test_factor", sample_id=1, axis="a", hypothesis="mix"),
                                  {"content": "完成"}, APPROVED]
        agent = Agent(model, adaptive_registry(self.catalog, semantic_review=False),
                      adaptive_prompt(self.catalog))
        result = await agent.run("调查取消率上升，按州和买家类型分组")
        self.assertEqual(result.status, "completed", result.answer)
        self.assertIn("取消率变化 +25.000 个百分点", result.answer)

    async def test_requery_same_definition_then_retest_axis_is_rejected_cleanly(self):
        # 同一口径重查后，用新样本编号再检验同一维度：工具应提示「已检验」，不是让 verify 崩。
        again = request("compare_rate", sql=SPEC["sql"].replace("FROM orders o", "FROM  orders o"))
        retest = request("test_factor", sample_id=3, axis="a", hypothesis="within")
        result = await self.run_steps(SPEC, GROUP, again, retest, PROBE, DONE, APPROVED)
        self.assertEqual(result.status, "completed", result.answer)
        codes = [e.data.get("code") for e in self.events if e.kind == "tool.failed"]
        self.assertIn("bad_request", codes)
        self.assertNotIn("inconsistent_experiment",
                         [e.data.get("code") for e in self.events if e.kind == "verification.failed"])

    def test_inconsistent_experiment_is_feedback_not_user_clarification(self):
        # 模型重复检验同一维度：错误属于模型取证，不应变成向用户的澄清提问。
        from app.olist.adaptive import verify
        rows = [("2018-01", 10, 2, "无", 10, 10, 10, 10), ("2018-02", 10, 4, "无", 10, 10, 10, 10)]
        args = dict(metric="取消率", direction="up", periods=["2018-01", "2018-02"], population="all",
                    axes=["州"], axis_columns=["customer_state"], hit_definition="取消率",
                    probe_request="", stop_when="model", probe_required=False, probe_target=None,
                    factor_path={"order": "free", "stop": "model"},
                    comparison={"baseline": "2018-01", "target": "2018-02", "lag": None})
        sample = {"name": "compare_rate", "arguments": args,
                  "data": {"confirmed": True, "probe_required": False, "factor_path": args["factor_path"],
                           "rows": rows, "sample_key": "k", "population": {"id": "all"},
                           "comparison": args["comparison"]}}
        evidence = [sample,
                    {"name": "test_factor", "arguments": {"sample_id": 1, "axis": "a", "hypothesis": "mix"},
                     "data": {"sufficient": True, "rows": [["A", 10, 2, 10, 4]], "comparable": True}},
                    {"name": "test_factor", "arguments": {"sample_id": 1, "axis": "a", "hypothesis": "within"},
                     "data": {"sufficient": True, "rows": [["A", 10, 2, 10, 4]], "comparable": True}}]
        review = verify({"question": "调查取消率上升，按州分组"}, evidence, set())
        self.assertEqual(review.code, "inconsistent_experiment")
        self.assertEqual(review.clarification, "")
        self.assertIn("分组重复", review.feedback)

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

    async def test_premise_refuted_records_grouping_as_not_applicable(self):
        # 变化前提不成立时不做分组归因，四档里应记 not_applicable 而不是 failed。
        compare = dict(SPEC, direction="down")
        result = await self.run_steps(compare, APPROVED, question="取消率下降吗？")
        self.assertEqual(result.status, "completed", result.answer)
        passed = next(e for e in self.events if e.kind == "verification.passed")
        levels = {c["name"]: c["level"] for c in passed.data["checks"]}
        self.assertEqual(levels["分组与复查对账"], "not_applicable")

    async def test_verification_levels_are_recorded_four_ways(self):
        result = await self.run_steps(SPEC, GROUP, PROBE, DONE, APPROVED)
        self.assertEqual(result.status, "completed", result.answer)
        passed = next(e for e in self.events if e.kind == "verification.passed")
        levels = {c["name"]: c["level"] for c in passed.data["checks"]}
        self.assertEqual(levels["统计对象"], "passed")
        self.assertEqual(levels["比较窗口"], "not_applicable")
        self.assertEqual(levels["分组与复查对账"], "passed")
        self.assertIn("一致性对账", next(c for c in passed.data["checks"] if c["name"] == "分组与复查对账")["detail"])

    async def test_verification_levels_mark_missing_source(self):
        # 没有登记数值门槛核对规则时，命中条件只能是 not_available，不能显示为通过。
        result = await self.run_steps(SPEC, GROUP, DONE, APPROVED,
                                      question="调查取消率上升，不用复查")
        self.assertEqual(result.status, "completed", result.answer)
        passed = next(e for e in self.events if e.kind == "verification.passed")
        levels = {c["name"]: c["level"] for c in passed.data["checks"]}
        self.assertEqual(levels["命中条件"], "not_available")

    def test_planner_declared_probe_required_fills_unrecognized_phrasing(self):
        from app.olist.rate_task import RateTask, bind_task
        task = RateTask.model_validate(dict(
            metric="取消率", direction="up", periods=["2018-01", "2018-02"], population="all",
            axes=["州"], axis_columns=["customer_state"], hit_definition="取消率",
            probe_request="", probe_required=True))
        bound = bind_task(task, "调查取消率上升，按州分组", self.catalog)
        self.assertTrue(bound["probe_required"])

    def test_planner_declared_probe_required_cannot_override_negation(self):
        from app.olist.experiments import probe_intent
        self.assertFalse(probe_intent("调查取消率上升，不用去掉重点组", "", True))
        self.assertFalse(probe_intent("调查取消率上升，不需要对重点组做剔除复查", "", True))
        self.assertTrue(probe_intent("调查取消率上升，按州分组", "", True))
        self.assertTrue(probe_intent("调查取消率上升，剔除重点组复查", "", False))

    def test_verify_and_evaluate_share_one_evidence_walk(self):
        # verify 与 evaluate 的判定必须同源：同一份证据得到同样的惩罚/放行结论。
        from app.olist import progress
        review = verify({"question": "调查取消率上升，按州分组"}, [], set())
        self.assertEqual(review.code, "missing_sample")
        self.assertFalse(progress.walk([], 0, set(), progress.TaskSpec(
            metric="取消率", population="all", direction="up", baseline="2018-01", target="2018-02",
            axes=("州",), probe_required=False, probe_target=None, stop_when="model",
            order="free", stop="model").path(), [], confirmed=True).groups)

    def test_walk_reports_first_violation_only_in_strict_mode(self):
        from app.olist.progress import TaskSpec, walk
        spec = TaskSpec(metric="取消率", population="all", direction="up", baseline="2018-01",
                        target="2018-02", axes=("州",), probe_required=False, probe_target=None,
                        stop_when="model", order="free", stop="model")
        rows = [("2018-01", 10, 2, "无", 10, 10, 10, 10), ("2018-02", 10, 4, "无", 10, 10, 10, 10)]
        evidence = [
            {"name": "compare_rate", "arguments": {"axes": ["州"]},
             "data": {"confirmed": True, "probe_required": False, "rows": rows, "sample_key": "k"}},
            {"name": "test_factor", "arguments": {"sample_id": 1, "axis": "a", "hypothesis": "mix"},
             "data": {"rows": [["A", 10, 2, 10, 4]]}},
            {"name": "test_factor", "arguments": {"sample_id": 1, "axis": "a", "hypothesis": "within"},
             "data": {"rows": [["A", 10, 2, 10, 4]]}},
            {"name": "probe_driver", "arguments": {"test_id": 2}, "data": {"rows": []}},
        ]
        strict = walk(evidence, 1, {1}, spec.path(), rows, confirmed=True)
        self.assertIn("分组重复", strict.error)
        self.assertEqual(strict.probes, set())
        lenient = walk(evidence, 1, {1}, spec.path(), rows, confirmed=True, strict=False,
                       verify_numbers=False)
        self.assertEqual(lenient.error, "")
        self.assertEqual(len(lenient.groups), 1)

    def test_planner_declared_choice_fills_unsupported_phrasing(self):
        from app.olist.rate_task import RateTask, bind_task
        task = RateTask.model_validate(dict(
            metric="取消率", direction="up", periods=["2018-01", "2018-02"], population="all",
            axes=["州", "买家类型"], axis_columns=["customer_state", "customer_id"],
            hit_definition="取消率", probe_request="", choice=True))
        bound = bind_task(task, "调查取消率上升，按州和买家类型分组，二选一", self.catalog)
        self.assertEqual(bound["axes"], ["州"])

    def test_stopping_rule_keeps_planner_declaration_for_unlisted_phrasing(self):
        from app.olist.rate_task import stopping_rule
        # “找出…就停”不在旧词表里，会退回 model 丢掉规划器的判据。
        self.assertEqual(stopping_rule("找出主要因素就停", "major_within"), "major_within")
        self.assertEqual(stopping_rule("找出主要因素就停", "major_mix"), "major_mix")
        # 没有明确停止意图时仍为 model。
        self.assertEqual(stopping_rule("看主要因素", "major_within"), "model")
        # 明确提到解释类型时以题面为准。
        self.assertEqual(stopping_rule("找到主要的组内因素就停止", "major_mix"), "major_within")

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

    async def test_extra_dimension_after_declared_axes_are_exhausted(self):
        # Level 3：样本里只预留了一个维度，模型事后从实测候选中追加第二个维度。
        from tests.test_olist import fixture as make
        from app.olist import dimensions

        with TemporaryDirectory() as directory:
            orders = [SAMPLE["orders"].splitlines()[0]]
            rows = []
            for i in range(1, 13):
                period = "2018-01" if i <= 6 else "2018-02"
                status = "canceled" if i in (1, 2, 7, 8, 9) else "delivered"
                rows.append(f"e{i},u{i % 3},{status},{period}-08,,")
            orders = [orders[0], *rows]
            states = "\n".join(f"u{i},{i},{STATES[i]}" for i in range(3))
            catalog = make(Path(directory) / "data.db", orders="\n".join(orders),
                           customers="customer_id,customer_unique_id,customer_state\n" + states)
            columns = {c.column for c in dimensions.candidates(catalog)}
            self.assertIn("order_status", columns)
            self.assertTrue(next(c for c in dimensions.candidates(catalog)
                                 if c.column == "order_status").groupable)
            task = dict(metric="取消率", direction="up", periods=["2018-01", "2018-02"],
                        axes=["买家州"], axis_columns=["customer_state"], hit_definition="取消率")
            sql = ("SELECT substr(o.order_purchase_timestamp,1,7) AS period, o.order_id AS entity, "
                   "o.order_status='canceled' AS hit, c.customer_state AS a "
                   "FROM orders o JOIN customers c USING(customer_id)")
            replies = [
                {"content": json.dumps({"decision": "approve", "task": task}, ensure_ascii=False)},
                request("compare_rate", sql=sql),
                request("test_factor", sample_id=1, axis="a", hypothesis="mix"),
                request("test_dimension", sample_id=1, column="order_status"),
                {"content": "完成"},
                APPROVED,
            ]
            model = AsyncMock()
            model.chat.side_effect = replies
            agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog))
            result = await agent.run("2018年2月比1月取消率上升了吗？按买家州分组")
            self.assertEqual((result.status, result.calls), ("completed", 3), result.answer)
            self.assertEqual([e["name"] for e in result.evidence],
                             ["compare_rate", "test_factor", "test_dimension"])
            self.assertIn("按事后追加维度 order_status 检验", result.answer)

    async def test_extra_dimension_rejected_when_user_sets_stop_rule(self):
        # 用户限定了停止条件（major_mix）时不允许事后追加维度，且验证器的拒绝理由一致。
        from app.olist.progress import TaskSpec, walk

        task = TaskSpec(metric="取消率", population="all", direction="up", baseline="2018-01",
                        target="2018-02", axes=("买家州",), probe_required=False, probe_target=None,
                        stop_when="major_mix", order="free", stop="major_mix")
        rows = [("2018-01", 10, 2, "无"), ("2018-02", 10, 4, "无")]
        evidence = [
            {"name": "compare_rate", "arguments": {"axes": ["买家州"]},
             "data": {"confirmed": True, "probe_required": False, "factor_path": {"order": "free", "stop": "major_mix"},
                      "rows": rows, "sample_key": "k"}},
            {"name": "test_factor", "arguments": {"sample_id": 1, "axis": "a", "hypothesis": "mix"},
             "data": {"rows": [["A", 10, 2, 10, 4]]}},
            {"name": "test_dimension", "arguments": {"sample_id": 1, "column": "order_status"},
             "data": {"rows": [["delivered", 10, 2, 10, 4]], "sufficient": False}},
        ]
        strict = walk(evidence, 1, {1}, task.path(), rows, confirmed=True, path_axes=("买家州",))
        self.assertIn("追加维度只用于", strict.error)
        lenient = walk(evidence, 1, {1}, task.path(), rows, confirmed=True, path_axes=("买家州",),
                       strict=False, verify_numbers=False)
        self.assertEqual(lenient.extra, [])
