"""C4：用同义改写、否定、语序扰动量化中文正则约束的识别率。

对应参考：Dr.Spider 的扰动分类与 CheckList 的 MFT/INV/DIR 模板。
每个约束一组「应识别 / 不应识别」的对照句。识别率是现状度量，不是验收线：
未识别项应由规划器字段补位（`rate_task.PLAN` 已声明这些字段），正则只做兜底。
"""

import unittest

from app.olist.rate_task import factor_path, stopping_rule
from app.olist.experiments import requires_probe


def _probe(q):
    try:
        return requires_probe(q, q)
    except Exception:
        return False


def _stop(q):
    # 用非 model 的 proposed，才能看出正则有没有识别出解释类型（否则都回 model）。
    return stopping_rule(q, "major_mix")


def _order(q):
    try:
        return factor_path(q, ["买家州", "下单星期"], "model", None).order
    except Exception:
        return "error"


CASES = {
    "probe_required": (_probe, [
        "剔除重点组复查", "请剔除贡献最大的州再复查", "把同向贡献最大的组去掉后再算一次",
        "去掉该组重新统计", "想看看剔除重点组后的结果", "剔除掉贡献最大的那个州",
    ], [
        "不用剔除任何州", "不需要去掉重点组", "请勿剔除贡献最大的组", "不剔除最大组",
        "排除取消订单后分析已签收订单", "剔除空值再找重点组", "按州拆分",
    ]),
    "stopping_rule": (_stop, [
        "找到主要因素就停止", "找出主要解释即可", "解释到主要因素为止",
        "找到主要构成因素就停", "只要找到各州内部的主要因素就停止",
    ], [
        "不要提前停止", "找到主要因素也不要停", "别停下来继续查", "查完再说",
    ]),
    "factor_path": (_order, [
        "先查买家州，解释不了再查下单星期", "先看买家州，还可以看下单星期",
        "先按买家州，再按买家州和下单星期",
    ], []),
}


def measure():
    """返回每个约束的（命中, 总数）与未命中例句；供评测/文档引用。"""
    result = {}
    for name, (fn, positives, negatives) in CASES.items():
        hit_pos = [q for q in positives if _is_recognized(name, fn(q))]
        missed_pos = [q for q in positives if q not in hit_pos]
        hit_neg = [q for q in negatives if not _is_recognized(name, fn(q))]
        result[name] = {"positive_hits": len(hit_pos), "positive_total": len(positives),
                        "missed_positive": missed_pos, "negative_ok": len(hit_neg),
                        "negative_total": len(negatives)}
    return result


def _is_recognized(name, value):
    if name == "factor_path":
        return value in {"first", "both"}
    if name == "stopping_rule":
        return value != "model"
    return bool(value)


class PerturbationTests(unittest.TestCase):
    def test_measurement_baseline(self):
        """记录当前识别率；不要求 100%，未命中的改写要靠规划器字段补位。"""
        report = measure()
        # 否定句必须全部不被误判（正则的主要职责之一）
        self.assertEqual(report["probe_required"]["negative_ok"], report["probe_required"]["negative_total"])
        self.assertEqual(report["stopping_rule"]["negative_ok"], report["stopping_rule"]["negative_total"])
        # 现有正例的命中情况（当前实现）
        self.assertGreaterEqual(report["probe_required"]["positive_hits"], 5)
        self.assertGreaterEqual(report["stopping_rule"]["positive_hits"], 3)

    def test_planner_declaration_covers_unrecognized_rewrites(self):
        """正则漏掉的改写由规划器字段补位：把约束读的是模型声明，不是扩正则。"""
        from app.olist.experiments import probe_intent
        # 没提「主要」的口语句式：正则给 model，但规划器声明 major_mix 时保留声明。
        self.assertEqual(stopping_rule("找到关键的那一块就收工", "model"), "model")
        self.assertEqual(stopping_rule("找到主要的那个就收工", "major_mix"), "major_mix")
        # probe：正则认不出的口语说法，规划器声明为 True 时补位
        self.assertFalse(_probe("把最显眼的那伙单独拎出去重新算"))
        self.assertTrue(probe_intent("把最显眼的那伙单独拎出去重新算", "", True))
        # 否定仍然压制声明
        self.assertFalse(probe_intent("不用去掉重点组", "", True))


if __name__ == "__main__":
    unittest.main()

class SharedJudgementTests(unittest.TestCase):
    def test_direction_words_are_shared_between_the_two_surveys(self):
        # C1：月度调查与两期调查共用同一份方向词表，不再各写一份。
        from app.olist.rate_task import RateTask, check_request
        from app.olist.investigation import explicit_direction
        from app.olist.periods import UP_WORDS, DOWN_WORDS
        self.assertEqual(explicit_direction("增长"), "up")
        self.assertEqual(explicit_direction("下滑"), "down")
        task = RateTask.model_validate(dict(
            metric="x", direction="down", periods=["2018-01", "2018-02"],
            axes=["州"], axis_columns=["customer_state"], hit_definition="x"))
        for word in ("增长", "攀升", "提高"):
            with self.subTest(word=word), self.assertRaises(Exception):
                check_request(task, word + "了吗")

    def test_major_criterion_is_one_function(self):
        # C1：两套调查的「主要因素」判据共用 rates.major，避免阈值各写一份。
        from fractions import Fraction
        from app.olist.rates import major
        from app.olist.experiments import sufficient
        self.assertTrue(major(Fraction(1, 2), Fraction(1, 2)))
        self.assertFalse(major(Fraction(1, 5), Fraction(1, 2)))
        # sufficient 的 major_* 分支与 major 一致
        rows = [("2025-01", 10, 2), ("2025-02", 10, 8)]
        self.assertTrue(sufficient("major_mix", rows, Fraction(6, 20), Fraction(0)))
        self.assertFalse(sufficient("major_within", rows, Fraction(6, 20), Fraction(0)))

class DeclaredConflictTests(unittest.TestCase):
    def test_conflicts_between_planner_declaration_and_regex_are_recorded(self):
        # L2 剩余：规划器声明与正则读出不一致时只记录冲突，不覆盖判定。
        from app.olist.rate_task import RateTask, declared_conflicts
        task = RateTask.model_validate(dict(
            metric="取消率", direction="up", periods=["2018-01", "2018-02"],
            axes=["买家州", "下单星期"], axis_columns=["customer_state", "customer_id"],
            hit_definition="取消率", stop_when="major_within",
            investigation_order="both"))
        q = "先查买家州，解释不了再查下单星期，找到主要构成因素就停止"
        conflicts = declared_conflicts(task, q, "major_mix")
        self.assertTrue(any("stop_when" in c for c in conflicts))
        self.assertTrue(any("investigation_order" in c for c in conflicts))
        # 无冲突时返回空
        clean = RateTask.model_validate(dict(
            metric="取消率", direction="up", periods=["2018-01", "2018-02"],
            axes=["州"], axis_columns=["customer_state"], hit_definition="取消率"))
        self.assertEqual(declared_conflicts(clean, "调查取消率", "model"), [])

