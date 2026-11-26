"""以独立的报告变体测试在线验收的判分函数，不调用模型。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from check_agent import matches_report
from check_general import grade_delivery, grade_orders


JULY = "2026-07 整体转化率 4.6%（460 / 10000）"
REPORT = f"""2026-06 整体转化率 8.4%（840 / 10000）
{JULY}
新访客转化率 2% → 3%，流量占比 20% → 80%。
老访客转化率 10% → 11%，流量占比 80% → 20%。
固定 2026-06 的流量构成，2026-07 的整体转化率为 9.4%。
组内贡献 +1.00 个百分点，构成贡献 -4.80 个百分点，合计变化 -3.80 个百分点。
各组转化率均提高，但流量结构变化的影响更大，整体转化率反而下降。
这些数据只能描述指标变化，不能单独证明渠道或投放原因。"""


class GeneralGradingTests(unittest.TestCase):
    def test_delivery_checks_named_metrics_instead_of_the_number_of_fields(self):
        data = {"check": "structure_only", "filters": {"状态": "已签收"}, "source_id": None,
                "input_rows": 5, "purpose": "已签收运单平均逾期小时数"}
        answer = "未独立复算，平均逾期小时数 1.8。"
        values = {"n": 5, "avg_overdue_hours": 1.8, "overdue_orders": 3}
        self.assertEqual(grade_delivery([{**data, "values": values}], answer), "")
        self.assertEqual(grade_delivery([{**data, "values": {"结果": 1.8}}], answer), "")
        for invalid in [{"错误字段": 1.8}, {"n": 5, "overdue_orders": 3},
                        {**values, "overdue_orders": 4}, {**values, "平均逾期小时数": 3},
                        {"avg_overdue_hours": 3, "n": 1.8}]:
            with self.subTest(invalid=invalid):
                self.assertTrue(grade_delivery([{**data, "values": invalid}], answer))
        for patch in [{"input_rows": 3}, {"source_id": 1}, {"filters": {}}, {"check": "aggregate"}]:
            self.assertTrue(grade_delivery([{**data, "values": values, **patch}], answer))
        for invalid_answer in ["平均逾期 1.8", "未独立复算，平均逾期 11.8。"]:
            self.assertTrue(grade_delivery([{**data, "values": values}], invalid_answer))

    def test_orders_grade_references_and_verify_every_extra_total(self):
        metric = {"operation": "sum_product", "column": "单价", "other": "数量", "filters": {"状态": "已支付"}}
        total = {"check": "aggregate", "values": {"总体": 444}, "metric": metric}
        groups = {"check": "aggregate", "values": {"华北": 181, "华东": 170, "华南": 93},
                  "metric": {**metric, "group_by": "区域"}}
        values = {"选中合计": 351, "全部合计": 444, "占比（%）": 79.054054}
        share = {"check": "selection", "top_n": 2, "source_id": 2, "selected_groups": ["华北", "华东"],
                 "filters": metric["filters"], "values": values}
        answer = "占比 79.05%。"
        self.assertEqual(grade_orders([total, groups, share], answer), "")
        for patch in [{"source_id": 1}, {"source_id": 3}, {"check": "structure_only"}, {"top_n": 1},
                      {"values": {**values, "全部合计": 445}}, {"selected_groups": ["华北", "华南"]}]:
            self.assertTrue(grade_orders([total, groups, {**share, **patch}], answer))
        self.assertTrue(grade_orders([{**total, "values": {"总体": 0}}, groups, share], answer))
        self.assertTrue(grade_orders([total, groups, share], "占比 179.05%。"))

    def test_column_means_must_be_correct_but_cannot_replace_per_row_delay(self):
        filters = {"状态": "已签收"}
        def mean(column, value):
            return {"check": "aggregate", "metric": {"operation": "mean", "column": column, "filters": filters},
                    "values": {"总体": value}}

        planned = mean("预计小时", 28.8)
        actual = mean("实际小时", 29.4)
        result = {"check": "structure_only", "filters": filters, "input_rows": 5,
                  "purpose": "计算每单逾期小时的平均值", "values": {"结果": 1.8}}
        answer = "未独立复算，平均逾期小时数 1.8。"
        self.assertEqual(grade_delivery([planned, actual, result], answer), "")
        self.assertTrue(grade_delivery([planned, actual], answer))
        self.assertTrue(grade_delivery([mean("预计小时", 27), actual, result], answer))
        self.assertTrue(grade_delivery([planned, actual, {**result, "values": {"结果": 0.6}}], answer))

    def test_delivery_scoped_names_preserve_units_and_denominators(self):
        average = "已签收运单平均逾期小时数（小时）"
        subset = "已签收运单中逾期运单单均逾期小时数（小时）"
        percent = "已签收运单中逾期运单占比（%）"
        values = {average: 1.8, "已签收运单逾期小时数合计（小时）": 9, "已签收运单中逾期运单数量（单）": 3,
                  percent: 60, "已签收运单数量（单）": 5, subset: 3}
        fact = {"check": "structure_only", "input_rows": 5, "filters": {"状态": "已签收"}}
        answer = "未独立复算，平均逾期小时数 1.8。"
        self.assertEqual(grade_delivery([{**fact, "values": values}], answer), "")
        for invalid in [{subset: 1.8}, {**values, subset: 1.8}, {**values, percent: 0.6},
                        {"平均逾期小时数（分钟）": 1.8}, {"已取消运单平均逾期小时数（小时）": 1.8}]:
            with self.subTest(values=invalid):
                self.assertTrue(grade_delivery([{**fact, "values": invalid}], answer))


class GradingTest(unittest.TestCase):
    def test_equivalent_values(self):
        for name, report in [("变化归因", REPORT), ("单月查询", JULY)]:
            self.assertTrue(matches_report(name, report))
            self.assertTrue(matches_report(name, report.replace("4.6%", "4.60%").replace("+1.00 ", "+1 ")))

    def test_interval_rejects_missing_or_out_of_range_rows(self):
        june = "2026-06 整体转化率 8.4%（840 / 10000）"
        august = "2026-08 整体转化率 5%（5 / 100）"
        full = "\n".join([june, JULY, august])
        self.assertTrue(matches_report("连续区间", full))
        self.assertFalse(matches_report("连续区间", "\n".join([june, august])))
        self.assertFalse(matches_report("连续区间", full + "\n2026-09 整体转化率 6%（6 / 100）"))

    def test_unjustified_or_duplicate_assertions(self):
        for extra in ("七月转化率为99%。", "广告投放导致了整体下降。", JULY):
            self.assertFalse(matches_report("变化归因", REPORT + "\n" + extra))
            self.assertFalse(matches_report("单月查询", JULY + "\n" + extra))

    def test_wrong_value_direction_or_missing_fact(self):
        for original, changed in (("9.4%", "9.41%"), ("4.6%", "4.61%"), ("-4.80", "+4.80"),
                                  ("460 / 10000", "46 / 1000"), ("均提高", "均下降"),
                                  ("组内贡献", "构成贡献"), ("不能单独证明", "证明")):
            with self.subTest(original=original):
                self.assertFalse(matches_report("变化归因", REPORT.replace(original, changed)))
        lines = REPORT.splitlines()
        for i in range(len(lines)):
            self.assertFalse(matches_report("变化归因", "\n".join(lines[:i] + lines[i + 1:])))
        self.assertFalse(matches_report("未知任务", REPORT))
