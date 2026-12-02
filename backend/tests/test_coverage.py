"""月度覆盖检查必须区分原表空白、筛选后为空、已知零值与趋势反转。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.olist import coverage, rates, sales
from app.olist.agent import execute_sql, verify_results
from app.olist.investigation import remember
from tests.test_olist import SAMPLE, fixture


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def summary(self, orders, mode="decline"):
        lines = [SAMPLE["orders"].splitlines()[0]]
        items = [SAMPLE["order_items"].splitlines()[0]]
        reviews = [SAMPLE["order_reviews"].splitlines()[0]]
        for i, (day, price, hit) in enumerate(orders):
            status = "canceled" if price is None else "delivered"
            actual = "2018-10-02" if hit else "2018-10-01"
            lines.append(f"k{i},x,{status},2018-{day},{actual},2018-10-01")
            if price is not None:
                items.append(f"k{i},1,p,s,{price},0")
                reviews.append(f"r{i},k{i},{1 if hit else 5},2018-10-02,")
        catalog = fixture(self.root / "orders.db", orders="\n".join(lines), order_items="\n".join(items),
                          order_reviews="\n".join(reviews))
        scope = {"mode": mode, "target": "2018-08", "baseline": "2018-07", "focus": [], "direction": "up",
                 "hypotheses": ["volume", "order_value"] if mode == "decline" else ["regions_within"]}
        query = sales.overview if mode == "decline" else rates.query
        evidence = [{"data": execute_sql(catalog, query(scope))}]
        return scope, evidence, verify_results(scope, evidence)

    def test_cancelled_tail_reverses_trend_and_blocks_hypotheses_and_memory(self):
        scope, evidence, review = self.summary([
            ("07-01", 10, False), ("07-29", 10, False), ("07-31", 80, False),
            ("08-01", 20, False), ("08-29", 20, False), ("08-31", None, False)])
        self.assertEqual(review.code, "window_sensitive")
        self.assertEqual(review.sources, ((1,),))
        self.assertIn("原表 3/31 天，入选 2 天", review.answer)
        self.assertIn("1–29 日，商品额 20.00 → 40.00", review.answer)
        self.assertIn("1–28 日，商品额 10.00 → 20.00", review.answer)
        for word in ("贡献", "假设核验", "降幅来自"):
            self.assertNotIn(word, review.answer)
        memory = remember(scope, evidence)
        self.assertEqual(memory["findings"], {"window_sensitive": True, "tests": []})
        self.assertEqual(memory["goal"]["target"], "2018-08")
        self.assertEqual(memory["evidence_ids"], [1])

    def test_last_day_alone_can_hide_a_reversal(self):
        _, _, review = self.summary([("07-01", 2, False), ("07-15", 8, False), ("07-31", 1, False),
                                     ("08-01", 5, False), ("08-15", 1, False)])
        self.assertEqual(review.code, "window_sensitive")
        self.assertIn("1–15 日，商品额 10.00 → 6.00", review.answer)
        self.assertIn("1–14 日，商品额 2.00 → 5.00", review.answer)

    def test_no_common_sample_is_not_a_zero(self):
        _, _, review = self.summary([("07-31", 3, False), ("08-01", 1, False)])
        self.assertEqual(review.code, "window_sensitive")
        self.assertIn("共同窗口缺少可比样本", review.answer)
        self.assertNotIn("0.00 →", review.answer)

    def test_raw_month_absent(self):
        _, _, review = self.summary([("07-01", 3, False)])
        self.assertIn("2018-08 原表没有下单记录", review.clarification)

    def test_no_eligible_orders(self):
        _, _, review = self.summary([("07-01", 3, False), ("08-01", None, False)])
        self.assertIn("有下单记录，但没有已签收订单", review.clarification)

    def test_observed_zero_value_and_one_missing_day(self):
        orders = [(f"07-{day:02}", 0, False) for day in range(1, 32)]
        orders.extend((f"08-{day:02}", 1, False) for day in range(1, 32) if day != 9)
        _, _, review = self.summary(orders)
        self.assertEqual(review.code, "sales_investigation")
        self.assertIn("商品额 0.00 → 30.00", review.answer)
        self.assertIn("基期为零，不计算增幅", review.answer)
        self.assertIn("原表 30/31 天", review.answer)
        self.assertIn("无法区分零成交与数据未覆盖", review.answer)

    def test_full_february_does_not_require_31_days(self):
        for year, days in ((2019, 28), (2020, 29)):
            rows = [[f"{year}-01", 31, 31, 3100, 31, 31, 31, 31, days, 100*days, days-1, 100*(days-1)],
                    [f"{year}-02", days, days, 100*days, days, days, days, days, days, 100*days, days-1, 100*(days-1)]]
            self.assertEqual(coverage.assess("decline", rows), coverage.Check())

    def test_rate_compares_exact_ratios_not_hit_counts(self):
        orders = [("07-01", 1, True), ("07-31", 1, False), ("07-31", 1, False),
                  ("08-01", 1, True), ("08-19", 1, False)]
        for mode in ("late", "bad_review"):
            with self.subTest(mode=mode), TemporaryDirectory() as directory:
                self.root = Path(directory)
                scope, evidence, review = self.summary(orders, mode)
                self.assertEqual(review.code, "window_sensitive")
                self.assertIn("1/1 → 1/2，比率下降", review.answer)
                self.assertNotIn("假设核验", review.answer)
                self.assertNotIn("direction_confirmed", remember(scope, evidence)["findings"])
