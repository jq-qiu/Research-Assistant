"""固定查询结果，仅篡改最终报告，检查评测能否独立发现渲染错误。"""

from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from check_monthly import CASES, check
from check_transfer import passes
from evals.monthly_grading import report_error


def evidence(title, rows):
    return {"summary": title, "data": {"rows": rows}}


LATE = next(c for c in CASES if c.mode == "late" and not c.follow)
SALES = next(c for c in CASES if c.mode == "decline" and not c.drill)

RATE_FACTS = [
    evidence("核对物流延迟率和样本量", [["2018-07", 6156, 208, 1, 31, 31, 31, 5565, 162, 5383, 155],
                                     ["2018-08", 6351, 393, 1, 31, 29, 29, 6351, 393, 6340, 393]]),
    evidence("按买家州分解比率变化", [["SP", 2712, 100, 3164, 285], ["其他", 3444, 108, 3187, 108]]),
    evidence("剔除重点组复查趋势", [["2018-07", 3444, 108, 1], ["2018-08", 3187, 108, 1]]),
]
RATE = """2018-08 比 2018-07，物流延迟率变化 +2.809 个百分点。[1]
208/6,156（3.379%）→ 393/6,351（6.188%）。
2018-07 原表 31/31 天，入选 31 天，最后下单日为 31 日。2018-08 原表 31/31 天，入选 29 天，最后下单日为 29 日。
部分日期有下单记录，但没有符合口径的样本，不能据此断定数据丢失。
两月均取 1–29 日，命中数/样本数为 162/5,565 → 393/6,351，比率上升。
两月均取 1–28 日，命中数/样本数为 155/5,383 → 393/6,340，比率上升。
按买家州分解比率变化 [2]
样本构成变化贡献 +0.032 个百分点，组内比率变化贡献 +2.777 个百分点。
SP 合计贡献 +2.863 个百分点。
剔除同向贡献最大的组 SP 后，3.136% → 3.389%，趋势仍成立。剩余命中数/样本数为 108/3,444 → 108/3,187。[3]"""

SALES_FACTS = [
    evidence("核对订单量和客单价", [
        ["2018-03", 7003, 7003, 95335625, 8017, 31, 31, 31, 7003, 95335625, 6839, 92896942],
        ["2018-05", 6749, 6749, 97754469, 7810, 31, 31, 31, 6749, 97754469, 6617, 95316341]])
]
GROWTH = """2018-05 比 2018-03 增长 24,188.44，未出现销售额下降，停止追查降幅。 [1]
全站已签收订单，按下单月计算商品额，不含运费，单位为巴西雷亚尔。
订单量与客单价 [1]
商品额 953,356.25 → 977,544.69，订单 7,003 → 6,749 单。
客单价 136.14 → 144.84。
先固定基期客单价，订单量贡献 -34,578.39，客单价贡献 +58,766.83，合计 +24,188.44。"""


def score(answer, facts=RATE_FACTS, case=LATE):
    session = Mock()
    session.read.return_value = (1, [], {"goal": {"mode": case.mode, "direction": case.direction}})
    result = SimpleNamespace(status="completed", answer=answer, evidence=facts)
    return check(case, result, session, [])


class MonthlyGradingTests(unittest.TestCase):
    def test_sales_reversal_requires_both_windows_and_no_attribution(self):
        rows = [["2018-07", 6159, 6159, 86795346, 6963, 31, 31, 31, 5568, 78554248, 5386, 75608887],
                ["2018-08", 6351, 6351, 83857664, 7142, 31, 29, 29, 6351, 83857664, 6340, 83703060]]
        totals = [row[:5] for row in rows]
        answer = """按库内现有记录，2018-08 比 2018-07 下降 29,376.82（-3.38%）。[1]
全站已签收订单，按下单月计算商品额，不含运费，单位为巴西雷亚尔。
商品额 867,953.46 → 838,576.64，订单 6,159 → 6,351 单。
2018-07 原表 31/31 天，入选 31 天，最后下单日为 31 日。2018-08 原表 31/31 天，入选 29 天，最后下单日为 29 日。
部分日期有下单记录，但没有符合口径的样本，不能据此断定数据丢失。
两月均取 1–29 日，商品额 785,542.48 → 838,576.64 雷亚尔（+6.75%）。
两月均取 1–28 日，商品额 756,088.87 → 837,030.60 雷亚尔（+10.71%）。
涨跌方向随比较窗口改变，暂停整月归因。"""
        result = SimpleNamespace(answer=answer, evidence=[evidence("汇总", rows)])
        self.assertEqual(report_error(result, "decline", totals), "")
        for wrong in (answer.replace("-3.38%", "+3.38%"), answer.replace("+6.75%", "-6.75%"),
                      answer.replace("1–28", "1–29"), answer.replace("837,030.60", "837,030.61"),
                      answer.replace("暂停整月归因", ""), answer + "\n降幅来自客单价下降。"):
            result.answer = wrong
            self.assertTrue(report_error(result, "decline", totals))
        result.answer = answer
        rows[1][-1] += 1
        self.assertTrue(report_error(result, "decline", totals))

    def test_rate_rejects_each_wrong_claim_with_the_same_evidence(self):
        self.assertEqual(score(RATE), "")
        for original, wrong in [
            ("2018-08", "2018-06"), ("物流延迟率", "差评率"), ("+2.809", "-2.809"),
            ("变化 +", "下降 "), ("个百分点", "%"), ("3.379%", "6.188%"), ("6.188%", "6.187%"),
            ("208/", "209/"), ("6,351", "6,350"), ("208/6,156", "6,156/208"),
            ("→ 393", "← 393"), ("[1]", "[2]"), ("[3]", "[3][99]"),
            ("[2]", "[1][2]"), ("3.136%", "3.999%"), ("108/3,187", "108/3,188"),
            ("趋势仍成立", "趋势反转"), ("组 SP 后", "组 其他 后"),
            ("+0.032", "-0.032"), ("+2.777", "+2.776"), ("SP 合计", "其他 合计"), ("2.863", "2.864"),
            ("入选 29 天", "入选 31 天"), ("1–28 日", "1–30 日"), ("155/5,383", "150/5,383"),
        ]:
            with self.subTest(wrong=wrong):
                self.assertIn(original, RATE)
                self.assertTrue(score(RATE.replace(original, wrong, 1)))

    def test_rate_allows_equivalent_language_and_rounding(self):
        other = (RATE.replace("变化 +2.809", "上升 2.81").replace("物流延迟率", "订单晚到率")
                 .replace("3.379%", "3.38%").replace("6.188%", "6.19%").replace("6,351", "6351")
                 .replace("2018-08 比 2018-07", "2018年8月较2018年7月"))
        self.assertEqual(score(other), "")
        self.assertTrue(score(other.replace("2.81", "2.80")))
        self.assertTrue(score(RATE + "\n物流延迟率从 6.188% 降至 3.379%。[1]"))

    def test_growth_corrects_false_premise(self):
        self.assertEqual(score(GROWTH, SALES_FACTS, SALES), "")
        self.assertEqual(score(GROWTH.replace("增长", "增加"), SALES_FACTS, SALES), "")
        for original, wrong in [
            ("增长", "下降"), ("24,188.44", "24,188.43"), ("2018-03", "2018-04"),
            ("雷亚尔", "美元"), ("不含运费", "含运费"), ("953,356.25", "953,356.24"),
            ("7,003", "7,004"), ("136.14", "136.15"), ("未出现", "出现"),
            ("[1]", "[5]"), ("商品额 953", "支付额 953"),
            ("-34,578.39", "+34,578.39"), ("+58,766.83", "-58,766.83"), ("合计 +", "合计 -"),
        ]:
            with self.subTest(wrong=wrong):
                self.assertIn(original, GROWTH)
                self.assertTrue(score(GROWTH.replace(original, wrong, 1), SALES_FACTS, SALES))

    def test_follow_up_uses_actual_change_even_when_requested_direction_is_up(self):
        case = next(c for c in CASES if c.mode == "late" and c.follow)
        facts = [evidence("核对物流延迟率和样本量", [
            ["2018-05", 6749, 443, 1, 31, 31, 31, 6617, 442, 6479, 442],
            ["2018-06", 6096, 71, 1, 30, 30, 30, 6096, 71, 5973, 71]])]
        report = """2018-06 比 2018-05，物流延迟率下降 5.399 个百分点。[1]
443/6,749（6.564%）→ 71/6,096（1.165%）。
未出现预期的上升，停止追查。"""
        self.assertEqual(score(report, facts, case), "")
        for wrong in [report.replace("下降", "上升"), report.replace("上升", "下降"),
                      report.split("未出现")[0], report.replace("百分点", "百分比")]:
            self.assertTrue(score(wrong, facts, case))

    def test_transfer_checks_window_and_unrounded_rate_change(self):
        expected = [["2018-03", 6774, 99, 1], ["2018-05", 6506, 72, 1]]
        facts = [evidence("核对45天复购率和样本量", expected),
                 evidence("按买家州分解比率变化", [["SP", 6774, 99, 6506, 72]])]
        report = """2018-05 比 2018-03，45 天复购率变化 -0.355 个百分点。[1]
99/6,774（1.461%）→ 72/6,506（1.107%）。
按买家州分解比率变化 [2]
样本构成变化贡献 +0.000 个百分点，组内比率变化贡献 -0.355 个百分点。
SP 合计贡献 -0.355 个百分点。"""
        result = SimpleNamespace(answer=report, status="completed", evidence=facts)
        self.assertTrue(passes("窗口", result, expected))
        # 两个展示值之差为 -0.354，原始分数之差应舍入为 -0.355。
        for old, new in [("45 天", "90 天"), ("-0.355", "-0.354"), ("-0.355", "+0.355"),
                         ("[2]", "[3]"), ("1.461%", "1.460%")]:
            result.answer = report.replace(old, new, 1)
            self.assertFalse(passes("窗口", result, expected))

    def test_bad_evidence_fails_instead_of_crashing(self):
        for facts in [[], [{}], [evidence("汇总", [])], [evidence("汇总", [[1], [2]])]]:
            self.assertTrue(score(RATE, facts))
        facts = deepcopy(RATE_FACTS)
        facts[0]["data"]["rows"][0][3] = 0
        self.assertTrue(score(RATE, facts))
        for index in [1, 2]:
            facts = deepcopy(RATE_FACTS)
            facts[index]["data"]["rows"][0][2] += 1
            self.assertTrue(score(RATE, facts))
