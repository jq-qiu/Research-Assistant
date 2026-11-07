"""以独立的报告变体测试在线验收的判分函数，不调用模型。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from check_agent import matches_report


JULY = "2026-07 整体转化率 4.6%（460 / 10000）"
REPORT = f"""2026-06 整体转化率 8.4%（840 / 10000）
{JULY}
新访客转化率 2% → 3%，流量占比 20% → 80%。
老访客转化率 10% → 11%，流量占比 80% → 20%。
固定 2026-06 的流量构成，2026-07 的整体转化率为 9.4%。
组内贡献 +1.00 个百分点，构成贡献 -4.80 个百分点，合计变化 -3.80 个百分点。
各组转化率均提高，但流量结构变化的影响更大，整体转化率反而下降。
这些数据只能描述指标变化，不能单独证明渠道或投放原因。"""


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
