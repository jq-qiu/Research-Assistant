"""参考答案独立核算，错误字段即使给出相同汇总也不能通过评分。"""

from copy import deepcopy
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from check_reliability import score
from compare_reliability import compare
from reliability_cases import COUNTS, GROUPS, REFERENCES, SCHEMAS, TRIALS


class ReliabilityEvalTests(unittest.TestCase):
    def test_paired_scoring_rechecks_answers_instead_of_trusting_labels(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        before, after = folder / "before", folder / "after"
        batch = hashlib.sha256((Path(__file__).resolve().parents[2] / "evals/reliability_cases.py").read_bytes()).hexdigest()
        rows = [dict(batch=batch, key=c.key, trial=t, model="测试", budget={}, status="needs_input",
                     answer="请提供单位", evidence=[], verdict="通过", tokens=123, seconds=1)
                for c in TRIALS for t in (1, 2)]

        def write(path, values):
            path.write_text("\n".join(json.dumps(r) for r in values), encoding="utf-8")

        write(before, rows)
        write(after, rows)
        summary = compare(before, after)["after"]
        self.assertEqual((summary["passed"], summary["always_passed"], summary["tokens"]), (2, 1, 16 * 123))
        for bad in (rows[:-1], [*rows, rows[0]], [dict(rows[0], batch="错误"), *rows[1:]],
                    [dict(rows[0], model="另一个模型"), *rows[1:]]):
            write(after, bad)
            with self.assertRaises(ValueError):
                compare(before, after)

    def test_reference_counts_and_boundaries(self):
        for case in TRIALS:
            if case.missing:
                continue
            with self.subTest(case=case.key), closing(sqlite3.connect(":memory:")) as db:
                db.executescript(SCHEMAS[case.db])
                rows = list(db.execute(REFERENCES[case.reference]))
                for month in case.periods:
                    for i, label in enumerate(GROUPS[case.db]):
                        samples = [r[2] for r in rows if r[0] == month and r[3] == label]
                        self.assertEqual((len(samples), sum(samples)), (2, COUNTS[case.db][month][i]))

    def test_field_swap_with_equal_aggregates_is_not_a_pass(self):
        case = TRIALS[0]
        sample = dict(name="compare_rate", arguments=dict(periods=list(case.periods), direction="up",
                      sql=REFERENCES["response"]), data={"rows": [["2026-05", 4, 1], ["2026-06", 4, 3]]})
        group = dict(name="test_factor", arguments={"sample_id": 1},
                     data={"rows": [["一组", 2, 0, 2, 2], ["二组", 2, 1, 2, 1]]})
        result = SimpleNamespace(status="completed", evidence=[sample, group], answer="变化 +50.000 个百分点。[1]\n"
            "期次 2026-05 · 样本数 4 · 命中数 1 · 期次 2026-06 · 样本数 4 · 命中数 3 · [2]")
        self.assertEqual(score(case, result), "通过")
        wrong = deepcopy(result)
        wrong.evidence[0]["arguments"]["sql"] = REFERENCES["response"].replace("response_seconds", "resolution_seconds")
        self.assertEqual(score(case, wrong), "理解错误")
        cost = next(c for c in TRIALS if c.reference == "cost")
        same_numbers = deepcopy(result)
        same_numbers.evidence[0]["arguments"]["sql"] = REFERENCES["cost"]
        self.assertEqual(score(cost, same_numbers), "通过")
