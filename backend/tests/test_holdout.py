"""用独立 SQLite 查询校验留出数据，并区分评分器的四种失败。"""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from check_holdout import COUNTS, GROUPS, SCHEMAS, TRIALS, score


class HoldoutTests(unittest.TestCase):
    def test_independent_period_and_group_counts(self):
        queries = {
            "cinema": "SELECT visit_month,hall,COUNT(*),SUM(wait_minutes>15) FROM admission GROUP BY 1,2",
            "dispatch": """SELECT sent_month,hub,COUNT(*),SUM(parcel IN
                (SELECT parcel FROM incident WHERE kind='破损')) FROM shipment GROUP BY 1,2""",
        }
        for name, ddl in SCHEMAS.items():
            with closing(sqlite3.connect(":memory:")) as db:
                db.executescript(ddl)
                expected = [(month, group, 2, hits[i]) for month, hits in COUNTS[name].items()
                            for i, group in enumerate(GROUPS[name])]
                self.assertEqual(sorted(db.execute(queries[name])), sorted(expected))

    def test_wrong_direction_calculation_clarification_and_failure_are_distinct(self):
        case = TRIALS[4]
        args = dict(periods=list(case.periods), direction=case.direction)
        result = SimpleNamespace(status="completed", answer="变化 +25.000 个百分点。[1]\n"
            "期次 2025-12 · 样本数 4 · 命中数 2 · 期次 2026-01 · 样本数 4 · 命中数 3 · 未出现预期的下降",
            evidence=[dict(name="compare_rate", arguments=args, data={"rows": [["2025-12", 4, 2], ["2026-01", 4, 3]]})])
        self.assertEqual(score(case, result), "通过")
        result.answer = result.answer.replace("+25", "-25")
        self.assertEqual(score(case, result), "计算错误")
        args["periods"].reverse()
        self.assertEqual(score(case, result), "理解错误")
        result.status = "needs_input"
        self.assertEqual(score(case, result), "澄清错误")
        result.status = "failed"
        self.assertEqual(score(case, result), "执行失败")

    def test_batch2_independent_counts_match_queries(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
        from holdout_cases import BATCH2
        queries = {
            "clinic": "SELECT seen_month,clinic,COUNT(*),SUM(wait_minutes>15) FROM visit GROUP BY 1,2",
            "repair": "SELECT opened_month,crew,COUNT(*),SUM(rework) FROM work_order GROUP BY 1,2",
        }
        for name, ddl in BATCH2["schemas"].items():
            with closing(sqlite3.connect(":memory:")) as db:
                db.executescript(ddl)
                got = {(m, g): (n, hits) for m, g, n, hits in db.execute(queries[name])}
                # COUNTS 存每期逐组命中数，与独立 SQL 查出的每期逐组计数一致。
                for month, per_group in BATCH2["counts"][name].items():
                    for expected_hits, group in zip(per_group, BATCH2["groups"][name], strict=True):
                        self.assertEqual(got[(month, group)], (2, expected_hits))

    def test_batch2_grades_with_same_scorer(self):
        from holdout_cases import BATCH2
        trials, counts, groups, schemas = BATCH2["trials"], BATCH2["counts"], BATCH2["groups"], BATCH2["schemas"]
        case = trials[0]   # 2025-04 → 2025-05，上升：(1+1)=2 → (2+2)=4
        args = dict(periods=list(case.periods), direction=case.direction)
        result = SimpleNamespace(status="completed", answer="变化 +50.000 个百分点。[1]\n"
            "期次 2025-04 · 样本数 4 · 命中数 2 · 期次 2025-05 · 样本数 4 · 命中数 4 ",
            evidence=[dict(name="compare_rate", arguments=args,
                           data={"rows": [["2025-04", 4, 2], ["2025-05", 4, 4]]}),
                      dict(name="test_factor", arguments={"sample_id": 1},
                           data={"rows": [["一院", 2, 1, 2, 2], ["二院", 2, 1, 2, 2]]})])
        # 第 [2] 行缺失引用：报告列应判计算错误
        self.assertEqual(score(case, result, counts=counts, groups=groups), "计算错误")

    def test_holdout_execution_column_is_decidable(self):
        # B4：execution 列不再恒为 not_available——给 classify 传 execution_check 后
        # 通过 / 计算错误 / 理解错误 都各自有结论。
        from four_axis import classify
        from trajectory import Expectation

        case = TRIALS[0]

        def check(verdict):
            return lambda r: (verdict == "通过", f"独立评分：{verdict}")

        good = SimpleNamespace(status="completed", answer="", evidence=[], reason="")
        columns = classify(good, Expectation(("compare_rate",), "subset"), execution_check=check("通过"))
        self.assertEqual(columns["execution"]["result"], "passed")
        bad = classify(good, Expectation(("compare_rate",), "subset"), execution_check=check("计算错误"))
        self.assertEqual(bad["execution"]["result"], "failed")
        self.assertIn("计算错误", bad["execution"]["detail"])

    def test_batch2_new_trials_score_offline(self):
        # L8 扩题：新增「错误前提」与「反向比较」两题，离线用独立期望值判分。
        from holdout_cases import BATCH2
        by_key = {c.key: c for c in BATCH2["trials"]}
        self.assertIn("等候超时-错误前提", by_key)
        self.assertIn("返工率-反向比较", by_key)
        case = by_key["等候超时-错误前提"]
        res = SimpleNamespace(status="completed", answer=(
            "2025-05 比 2025-04，等候超时比变化 +50.000 个百分点。[1]\n"
            "期次 2025-04 · 样本数 4 · 命中数 2 · 剔除组 无 \n"
            "期次 2025-05 · 样本数 4 · 命中数 4 · 剔除组 无 \n"
            "未出现预期的下降，停止追查。"),
            evidence=[{"name": "compare_rate",
                       "arguments": {"periods": list(case.periods), "direction": case.direction},
                       "data": {"rows": [["2025-04", 4, 2], ["2025-05", 4, 4]]}}])
        self.assertEqual(score(case, res, counts=BATCH2["counts"], groups=BATCH2["groups"]), "通过")

