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
