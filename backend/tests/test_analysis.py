"""检查指标计算、输入缺失和跨期可比性。"""

import unittest
from fractions import Fraction
from pathlib import Path

from app.tools.analysis import aggregate, decompose, load_table, rate, reversal, verify_totals


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


class AnalysisTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = load_table(EXAMPLES / "segments.csv")
        cls.months = aggregate(cls.table, grouped=True)
        cls.june = cls.months["2026-06"]
        cls.july = cls.months["2026-07"]

    def test_overall_weighted_rates(self):
        result = aggregate(self.table, grouped=False)
        verify_totals(self.table, result)
        self.assertEqual(rate(result["2026-06"]), Fraction(840, 10000))
        self.assertEqual(rate(result["2026-07"]), Fraction(460, 10000))
        self.assertNotIn("groups", result["2026-07"])

    def test_reversal_and_contributions(self):
        self.assertTrue(reversal(self.june, self.july))
        self.assertFalse(reversal(self.june, self.june))
        self.assertEqual(decompose(self.june, self.july), {
            "fixed_pct": 9.4, "within_pp": 1.0, "mix_pp": -4.8, "total_pp": -3.8,
        })

    def test_missing_denominator(self):
        incomplete = load_table(EXAMPLES / "missing_visits.csv")
        self.assertEqual(incomplete.missing, ("visits",))
        self.assertFalse(incomplete.rows)
        self.assertNotEqual(self.table.version, incomplete.version)

    def test_changed_segments_require_clarification_in_both_directions(self):
        extra = {"visits": 500, "conversions": 60}
        changed = {"visits": 10500, "conversions": 520,
                   "groups": {**self.july["groups"], "其他访客": extra}}
        for fn in (reversal, decompose):
            for first, last in ((self.june, changed), (changed, self.june)):
                with self.subTest(tool=fn.__name__, before=first["visits"]):
                    with self.assertRaisesRegex(ValueError, "分组不一致"):
                        fn(first, last)

    def test_ungrouped_data_cannot_be_decomposed(self):
        for fn in (reversal, decompose):
            with self.subTest(tool=fn.__name__):
                with self.assertRaisesRegex(ValueError, "缺少分组"):
                    fn({"visits": 100, "conversions": 8}, self.july)
