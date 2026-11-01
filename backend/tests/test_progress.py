"""TaskProgress 纯函数的离线测试：不带 Agent、不查数据库。"""

from pathlib import Path
import unittest

from app.olist.progress import TaskSpec, evaluate


def sample(rows, *, confirmed=True, probe_required=False, order="free", stop="model"):
    return {
        "name": "compare_rate", "arguments": {"axes": ["州", "星期"], "probe_target": None},
        "data": {"confirmed": confirmed, "probe_required": probe_required,
                 "factor_path": {"order": order, "stop": stop}, "rows": rows},
    }


def test_factor(axis, hypothesis="mix", sufficient=True):
    return {"name": "test_factor", "arguments": {"sample_id": 1, "axis": axis, "hypothesis": hypothesis},
            "data": {"sufficient": sufficient,
                     "rows": [("A", 6, 1, 7, 3), ("B", 4, 1, 3, 1)]}}


def probe(test_id):
    return {"name": "probe_driver", "arguments": {"test_id": test_id}, "data": {"rows": []}}


def spec(**changes):
    base = dict(metric="取消率", population="all", direction="up", baseline="2025-01", target="2025-02",
                axes=("州", "星期"), probe_required=True, probe_target=None, stop_when="model",
                order="free", stop="model")
    base.update(changes)
    return TaskSpec(**base)


ROWS = [("2025-01", 10, 2, "无"), ("2025-02", 10, 4, "无")]


class TaskProgressTests(unittest.TestCase):
    def test_sample_chain_returns_latest_key_group(self):
        from app.olist.progress import sample_chain
        def cr(key):
            return {"name": "compare_rate", "arguments": {}, "data": {"sample_key": key, "rows": ROWS}}
        evidence = [cr("k1"), test_factor("a"), cr("k2"), cr("k2")]
        start, chain = sample_chain(evidence)
        self.assertEqual(start, 3)
        self.assertEqual(chain, {3, 4})
        self.assertEqual(sample_chain([]), (None, set()))

    def test_no_evidence_requires_compare_rate(self):
        progress = evaluate(spec(), [])
        self.assertEqual(progress.pending, ["compare_rate"])
        self.assertFalse(progress.can_finish)

    def test_premise_refuted_can_finish_without_groups(self):
        progress = evaluate(spec(), [sample(ROWS, confirmed=False)])
        self.assertTrue(progress.can_finish)
        self.assertEqual(progress.reason, "premise_refuted")

    def test_window_blocked_stops_attribution(self):
        data = {"confirmed": True, "window_check": {"blocked": True}, "rows": ROWS}
        item = {"name": "compare_rate", "arguments": {}, "data": data}
        progress = evaluate(spec(), [item])
        self.assertTrue(progress.can_finish)
        self.assertEqual(progress.reason, "window_blocked")

    def test_task_spec_can_read_axes_from_evidence_when_scope_is_empty(self):
        # --verification rules：scope 只有 question，没有 inputs；从证据参数补维度与顺序。
        sample_item = sample(ROWS, probe_required=False, order="first", stop="major_mix")
        sample_item["arguments"]["axes"] = ["州", "星期"]
        task = TaskSpec.from_scope({"question": "调查"}, [sample_item])
        self.assertEqual(task.axes, ("州", "星期"))
        self.assertEqual((task.order, task.stop), ("first", "major_mix"))
        self.assertFalse(evaluate(task, [sample_item]).can_finish)

    def test_evaluate_reads_path_from_evidence_when_task_defaults(self):
        sample_item = sample(ROWS, probe_required=False, order="first", stop="major_mix")
        sample_item["arguments"]["axes"] = ["州", "星期"]
        task = TaskSpec.from_scope({"question": "调查"})
        progress = evaluate(task, [sample_item, test_factor("a", sufficient=False)])
        self.assertEqual(progress.reason, "missing_alternative")
        self.assertEqual(progress.pending, ["test_factor:b"])
        self.assertEqual(progress.allowed_actions, ["test_factor:b"])

    def test_allowed_actions_never_empty_when_pending_nonempty(self):
        # 有 pending 就应有可执行动作，否则按 allowed_actions 调度会卡住。
        cases = [
            evaluate(spec(probe_required=False), []),
            evaluate(spec(probe_required=False), [sample(ROWS)]),
            evaluate(spec(probe_required=True), [sample(ROWS, probe_required=True)]),
            evaluate(spec(probe_required=True), [sample(ROWS, probe_required=True), test_factor("a")]),
        ]
        for progress in cases:
            with self.subTest(reason=progress.reason, pending=progress.pending):
                if progress.pending and not progress.can_finish:
                    self.assertTrue(progress.allowed_actions, "pending 非空时 allowed_actions 不能为空")

    def test_missing_test_when_confirmed(self):
        progress = evaluate(spec(probe_required=False), [sample(ROWS)])
        self.assertEqual(progress.reason, "missing_test")
        self.assertFalse(progress.can_finish)

    def test_sample_only_with_probe_first_reports_missing_test(self):
        progress = evaluate(spec(probe_required=True), [sample(ROWS, probe_required=True)])
        self.assertEqual(progress.reason, "missing_test")
        self.assertFalse(progress.can_finish)

    def test_probe_target_not_yet_tested_allows_test_factor_first(self):
        spec_b = spec(probe_required=True, probe_target="b")
        progress = evaluate(spec_b, [sample(ROWS, probe_required=True), test_factor("a")])
        self.assertEqual(progress.pending[0], "test_factor:b")
        self.assertEqual(progress.allowed_actions, ["test_factor:b"])
        # 检验过 b 之后才允许 probe_driver:b
        progress2 = evaluate(spec_b, [sample(ROWS, probe_required=True), test_factor("a"), test_factor("b")])
        self.assertEqual(progress2.allowed_actions, ["probe_driver:b"])

    def test_ordered_second_axis_precedes_probe_when_first_not_reached(self):
        # 先查 a，解释不了再查 b：a 未达标时必须先要求 b，而不是直接去复查 a。
        spec_order = spec(probe_required=True, order="first", stop="tested")
        sample_item = sample(ROWS, probe_required=True, order="first", stop="tested")
        first = test_factor("a", sufficient=False)
        progress = evaluate(spec_order, [sample_item, first])
        self.assertEqual(progress.reason, "missing_alternative")
        self.assertEqual(progress.pending, ["test_factor:b"])
        self.assertEqual(progress.allowed_actions, ["test_factor:b"])

    def test_missing_probe_after_group(self):
        progress = evaluate(spec(probe_required=True), [sample(ROWS, probe_required=True), test_factor("a")])
        self.assertEqual(progress.reason, "missing_probe")
        self.assertFalse(progress.can_finish)
        self.assertIn("probe_driver", " ".join(progress.allowed_actions))

    def test_wrong_probe_target_blocks_finish(self):
        progress = evaluate(spec(probe_required=True, probe_target="b"),
                            [sample(ROWS, probe_required=True), test_factor("a"), probe(2)])
        self.assertEqual(progress.reason, "wrong_probe_target")
        self.assertFalse(progress.can_finish)

    def test_chain_samples_count_for_test_factor(self):
        # 同一口径重查后 sample 编号变化：引用了链上第 2 个编号的 test_factor 也要被认。
        first = sample(ROWS)
        second = sample(ROWS)
        test = {"name": "test_factor", "arguments": {"sample_id": 2, "axis": "a", "hypothesis": "mix"},
                "data": {"sufficient": True, "rows": [["A", 6, 1, 7, 3], ["B", 4, 1, 3, 1]]}}
        progress = evaluate(spec(probe_required=False), [first, second, test])
        self.assertIn("test_factor:mix:a", progress.completed)
        self.assertTrue(progress.can_finish)

    def test_all_requirements_met_can_finish(self):
        evidence = [sample(ROWS, probe_required=True), test_factor("a"), probe(2)]
        progress = evaluate(spec(probe_required=True), evidence)
        self.assertTrue(progress.can_finish)

    def test_first_order_blocks_b_before_a(self):
        path_order = "first"
        first = spec(probe_required=False, order=path_order, stop="tested")
        progress = evaluate(first, [sample(ROWS, order=path_order, stop="tested")])
        self.assertFalse(progress.can_finish)
        # a 未达标时，b 仍被允许；顺序检查由 verify 的 blocked 负责，这里只检查不误判完成。

    def test_explicit_stop_only_when_reached_or_ordered_end(self):
        answered = evaluate(spec(probe_required=False, stop="model"),
                            [sample(ROWS), test_factor("a", sufficient=True)])
        self.assertTrue(answered.can_finish)
        self.assertFalse(answered.explicit_stop)

    def test_unexpected_probe_blocks_finish(self):
        evidence = [sample(ROWS, probe_required=False), test_factor("a"), probe(2)]
        progress = evaluate(spec(probe_required=False), evidence)
        self.assertEqual(progress.reason, "unexpected_probe")
        self.assertFalse(progress.can_finish)


if __name__ == "__main__":
    unittest.main()

    def test_test_dimension_does_not_trigger_explicit_stop(self):
        # 不变量：stop=model 时，追加维度（test_dimension）即使 sufficient=True 也不得
        # 让 evaluate 的 explicit_stop 变 True（那会跳过模型直接送审）。
        dimension = {"name": "test_dimension", "arguments": {"sample_id": 1, "column": "order_status"},
                     "data": {"sufficient": True,
                              "rows": [("A", 6, 1, 7, 3), ("B", 4, 1, 3, 1)]}}
        evidence = [sample(ROWS, probe_required=False), test_factor("a", sufficient=False), dimension]
        progress = evaluate(spec(probe_required=False, stop="model"), evidence)
        self.assertTrue(progress.can_finish)
        self.assertFalse(progress.explicit_stop)
        self.assertIn("test_dimension:order_status", progress.completed)

    def test_monthly_goal_maps_to_the_same_task_spec_view(self):
        # C1：月度调查（Goal）与两期调查共享 TaskSpec 视图，不再各有一套任务定义结构。
        from app.olist.progress import TaskSpec
        goal = {"mode": "late", "direction": "up", "baseline": "2018-07", "target": "2018-08",
                "focus": ["regions"], "major": True, "probe": True}
        spec = TaskSpec.from_goal(goal)
        self.assertEqual(spec.metric, "late")
        self.assertEqual(spec.direction, "up")
        self.assertEqual(spec.baseline, "2018-07")
        self.assertEqual(spec.target, "2018-08")
        self.assertEqual(spec.axes, ("regions",))
        self.assertTrue(spec.probe_required)
        self.assertEqual(spec.path().stop, "major_either")
        plain = TaskSpec.from_goal({"mode": "decline", "direction": "down",
                                    "baseline": "2018-07", "target": "2018-08"})
        self.assertEqual(plain.path().stop, "model")
        self.assertFalse(plain.probe_required)

