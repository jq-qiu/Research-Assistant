"""验证合成档案、回放基准与离线页面中的数据一致。"""

import json
import unittest
from datetime import datetime, timedelta
from statistics import mean

from generate import ROOT, SEED, make_bundle


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.bundle = make_bundle()
        self.daily = self.bundle["daily"]

    def test_reproducible(self):
        self.assertEqual(self.bundle, make_bundle(SEED))
        self.assertNotEqual(self.daily, make_bundle(SEED + 1)["daily"])

    def test_calendar(self):
        today = datetime.fromisoformat(self.bundle["now"]).date()
        expected = [(today - timedelta(days=i)).isoformat() for i in range(365, 0, -1)]
        self.assertEqual([r["date"] for r in self.daily], expected)
        self.assertTrue(self.bundle["synthetic"])

    def test_travel_gap(self):
        trip = [r for r in self.daily if "2026-07-18" <= r["date"] <= "2026-07-26"]
        self.assertEqual(len(trip), 9)
        self.assertTrue(all(r["activity"] is None for r in trip))
        self.assertTrue(any(r["bp"] for r in trip))
        self.assertTrue(any(r["glucose"] for r in trip))

    def test_coverage_and_means(self):
        counts = [sum(r[key] is not None for r in self.daily) for key in ("activity", "bp", "glucose")]
        self.assertEqual(counts, [345, 189, 87])
        steps = [r["activity"]["steps"] for r in self.daily[-90:] if r["activity"] is not None]
        self.assertEqual(len(steps), 86)
        self.assertEqual(round(mean(steps)), 7208)

    def test_import_and_ownership(self):
        reports = self.bundle["reports"]
        incoming = self.bundle["incoming"]
        self.assertEqual([r["id"] for r in reports], ["A", "C"])
        self.assertEqual(incoming["id"], "B")
        self.assertTrue(all(r["owner"] == self.bundle["user"] for r in reports + [incoming]))
        self.assertEqual(incoming["lines"][2], "体重 68 kg")
        self.assertEqual(reports[-1]["lines"][0], "体重 69 kg")

    def test_reminders(self):
        reminders = self.bundle["reminders"]
        self.assertEqual(len({r["id"] for r in reminders}), len(reminders))
        self.assertTrue(all(r["created"] < r["due"] for r in reminders))
        pending = [r for r in reminders if r["due"] > self.bundle["now"][:16]]
        self.assertEqual([r["due"] for r in pending], ["2026-12-17T20:00"])

    def test_exports(self):
        saved = json.loads((ROOT / "history.json").read_text(encoding="utf-8"))
        page = (ROOT / "demo.html").read_text(encoding="utf-8")
        embedded = page.split('<script id="data" type="application/json">')[1].split("</script>")[0]
        self.assertEqual(self.bundle, saved)
        self.assertEqual(self.bundle, json.loads(embedded))


if __name__ == "__main__":
    unittest.main()
