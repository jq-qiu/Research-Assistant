"""指标目录必须同时约束提示词、可执行维度、候选因素与口径来源。"""

import unittest

from app.olist.investigation import Goal, PLAN
from app.olist.semantics import DIMENSIONS, FACTORS, MEASURES, RATIOS
from app.retrieval.business import OLIST
from app.tools.base import NeedsInput


class SemanticLayerTests(unittest.TestCase):
    def test_semantic_contract(self):
        self.assertEqual(set(RATIOS), {k for k, s in MEASURES.items() if s.ratio})
        for code, spec in MEASURES.items():
            self.assertIn(code, PLAN)
            self.assertIn(spec.name, PLAN)
            self.assertTrue(set(spec.dimensions) <= DIMENSIONS.keys())
            self.assertTrue(set(spec.factors) <= FACTORS.keys())
            self.assertEqual(OLIST.ground(spec.source, [])[0]["id"], spec.source)
            for factor in spec.factors:
                goal = Goal(mode=code, direction="down", hypotheses=[factor])
                goal.check()
                self.assertTrue(set(goal.focus) <= set(spec.dimensions))

    def test_unknown_metric_or_factor_cannot_become_sql(self):
        for mode, factor in (("unregistered", "volume"), ("late", "fake_mix"), ("decline", "regions_mix")):
            with self.assertRaises(NeedsInput):
                Goal(mode=mode, direction="up", hypotheses=[factor]).check()
