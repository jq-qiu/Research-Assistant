"""四列归因与轨迹匹配的离线测试，不调用真实模型。"""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))

from four_axis import COLUMNS, classify, summary  # noqa: E402
from trajectory import Expectation, match  # noqa: E402


def result(status="completed", answer="", evidence=()):
    return SimpleNamespace(status=status, answer=answer, evidence=[dict(e) for e in evidence],
                           reason="" if status == "completed" else "invalid_plan")


def step(name, **arguments):
    return {"name": name, "arguments": arguments}


class TrajectoryTests(unittest.TestCase):
    def test_strict_requires_order_but_allows_extra_calls(self):
        names = ["compare_rate", "test_factor", "probe_driver"]
        self.assertTrue(match(names, Expectation(("compare_rate", "test_factor"), "strict"))[0])
        self.assertFalse(match(names, Expectation(("test_factor", "compare_rate"), "strict"))[0])

    def test_unordered_subset_and_super(self):
        names = ["compare_rate", "test_factor"]
        self.assertTrue(match(names, Expectation(("test_factor", "compare_rate"), "unordered"))[0])
        self.assertTrue(match(names, Expectation(("compare_rate",), "subset"))[0])
        self.assertFalse(match(names, Expectation(("compare_rate", "probe_driver"), "subset"))[0])
        self.assertFalse(match(names, Expectation(("compare_rate",), "super"))[0])
        self.assertTrue(match(names, Expectation(("compare_rate", "test_factor"), "super"))[0])

    def test_forbidden_and_argument_matching(self):
        names = [{"name": "probe_driver", "arguments": {"test_id": 2}}]
        self.assertFalse(match(names, Expectation(("probe_driver",), "unordered", forbidden=("probe_driver",)))[0])
        ok, reason = match(names, Expectation(("probe_driver",), "unordered", args={"probe_driver": {"test_id": 3}}))
        self.assertFalse(ok)
        self.assertTrue(match(names, Expectation(("probe_driver",), "unordered",
                                                 args={"probe_driver": {"test_id": 2}}))[0])


class FourAxisTests(unittest.TestCase):
    def test_clarification_is_passed_understanding_and_not_applicable_others(self):
        columns = classify(result(status="needs_input", answer="缺少会员等级字段"))
        self.assertEqual(columns["understanding"]["result"], "passed")
        self.assertEqual(columns["execution"]["result"], "not_applicable")
        self.assertEqual(columns["trajectory"]["result"], "not_applicable")
        self.assertEqual(columns["report"]["result"], "not_applicable")

    def test_completed_run_with_wrong_value_fails_execution_only(self):
        evidence = [step("compare_rate"), step("test_factor")]
        columns = classify(result(evidence=evidence, answer="完成"), Expectation(("compare_rate", "test_factor"), "strict"),
                           expected_value=[["x", 1]], report_check=lambda r: "")
        self.assertEqual(columns["understanding"]["result"], "passed")
        self.assertEqual(columns["execution"]["result"], "failed")
        self.assertEqual(columns["trajectory"]["result"], "passed")
        self.assertEqual(columns["report"]["result"], "passed")

    def test_wrong_path_fails_trajectory_while_execution_passes(self):
        evidence = [step("compare_rate"), step("test_factor")]
        columns = classify(result(evidence=evidence, answer="完成"), Expectation(("compare_rate", "probe_driver"), "subset"),
                           expected_value=None, report_check=lambda r: "缺少引用")
        self.assertEqual(columns["understanding"]["result"], "passed")
        self.assertEqual(columns["execution"]["result"], "not_available")
        self.assertEqual(columns["trajectory"]["result"], "failed")
        self.assertEqual(columns["report"]["result"], "failed")

    def test_failed_run_is_not_delivered_report(self):
        columns = classify(result(status="failed"), None, expected_value=None, report_check=lambda r: "")
        self.assertEqual(columns["report"]["result"], "failed")
        self.assertEqual(columns["trajectory"]["result"], "not_applicable")

    def test_failed_run_blames_understanding_only_for_plan_or_protocol_errors(self):
        plan_fail = classify(SimpleNamespace(status="failed", answer="", evidence=[], reason="invalid_plan"))
        self.assertEqual(plan_fail["understanding"]["result"], "failed")
        other = classify(SimpleNamespace(status="failed", answer="", evidence=[], reason="insufficient_evidence"),
                         None, expected_value=None, report_check=lambda r: "")
        self.assertEqual(other["understanding"]["result"], "passed")
        # 未交付完成时报告列记为失败，而不是通过。
        self.assertEqual(other["report"]["result"], "failed")

    def test_summary_counts_four_columns(self):
        rows = [classify(result(status="needs_input")), classify(result(evidence=[]))]
        counts = summary(rows)
        self.assertEqual(set(counts), set(COLUMNS))
        self.assertEqual(counts["understanding"]["passed"], 2)


if __name__ == "__main__":
    unittest.main()
