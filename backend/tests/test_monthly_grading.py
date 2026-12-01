"""固定查询结果，仅篡改最终报告，检查评测能否独立发现渲染错误。"""

from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from check_monthly import CASES, check


def evidence(title, rows):
    return {"summary": title, "data": {"rows": rows}}


LATE = next(c for c in CASES if c.mode == "late" and not c.follow)
SALES = next(c for c in CASES if c.mode == "decline" and not c.drill)

RATE_FACTS = [
    evidence("核对物流延迟率和样本量", [["2018-07", 6156, 208, 1], ["2018-08", 6351, 393, 1]]),
    evidence("按买家州分解比率变化", [["SP", 2712, 100, 3164, 285], ["其他", 3444, 108, 3187, 108]]),
    evidence("剔除重点组复查趋势", [["2018-07", 3444, 108, 1], ["2018-08", 3187, 108, 1]]),
]
RATE = """2018-08 比 2018-07，物流延迟率变化 +2.809 个百分点。[1]
208/6,156（3.379%）→ 393/6,351（6.188%）。
按买家州分解比率变化 [2]
剔除同向贡献最大的组 SP 后，3.136% → 3.389%，趋势仍成立。剩余命中数/样本数为 108/3,444 → 108/3,187。[3]"""

SALES_FACTS = [
    evidence("核对订单量和客单价", [["2018-03", 7003, 7003, 95335625, 8017], ["2018-05", 6749, 6749, 97754469, 7810]])
]
GROWTH = """2018-05 比 2018-03 增长 24,188.44，未出现销售额下降，停止追查降幅。 [1]
全站已签收订单，按下单月计算商品额，不含运费，单位为巴西雷亚尔。
订单量与客单价 [1]
商品额 953,356.25 → 977,544.69，订单 7,003 → 6,749 单。
客单价 136.14 → 144.84。"""


def score(answer, facts=RATE_FACTS, case=LATE):
    session = Mock()
    session.read.return_value = (1, [], {"goal": {"mode": case.mode, "direction": case.direction}})
    result = SimpleNamespace(status="completed", answer=answer, evidence=facts)
    return check(case, result, session, [])


class MonthlyGradingTests(unittest.TestCase):
    def test_rate_rejects_each_wrong_claim_with_the_same_evidence(self):
        self.assertEqual(score(RATE), "")
        for original, wrong in [
            ("2018-08", "2018-06"), ("物流延迟率", "差评率"), ("+2.809", "-2.809"),
            ("变化 +", "下降 "), ("个百分点", "%"), ("3.379%", "6.188%"), ("6.188%", "6.187%"),
            ("208/", "209/"), ("6,351", "6,350"), ("208/6,156", "6,156/208"),
            ("→ 393", "← 393"), ("[1]", "[2]"), ("[3]", "[3][99]"),
            ("[2]", "[1][2]"), ("3.136%", "3.999%"), ("108/3,187", "108/3,188"),
            ("趋势仍成立", "趋势反转"), ("组 SP 后", "组 其他 后"),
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
        ]:
            with self.subTest(wrong=wrong):
                self.assertIn(original, GROWTH)
                self.assertTrue(score(GROWTH.replace(original, wrong, 1), SALES_FACTS, SALES))

    def test_bad_evidence_fails_instead_of_crashing(self):
        for facts in [[], [{}], [evidence("汇总", [])], [evidence("汇总", [[1], [2]])]]:
            self.assertTrue(score(RATE, facts))
        facts = deepcopy(RATE_FACTS)
        facts[0]["data"]["rows"][0][3] = 0
        self.assertTrue(score(RATE, facts))
