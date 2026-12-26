"""固定对照口径，验证得分依赖最终引用与交付值，缺轮次时拒绝比较。"""

import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from app.olist.adaptive import adaptive_prompt, adaptive_registry
from app.runtime.agent import Agent
from tests.test_olist import APPROVED
from tests.test_semantic import request

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from adaptive_cases import CASES, ddl, expected
from adaptive_grading import FIELDS, grade
from check_branching import QUESTION, database, grade as grade_branch
from check_unseen_db import build
from compare_adaptive import compare


class BranchReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_script_stops_at_different_steps_on_real_queries(self):
        for swap in (False, True):
            with self.subTest(swap=swap), TemporaryDirectory() as folder:
                catalog = build(Path(folder), "connections", database(swap))
                # 两份数据使用同一段模型回复，是否发起第三次查询由实际聚合结果决定。
                task = dict(metric="每次连接断开的比例", direction="up", periods=["2025-01", "2025-02"],
                            axes=["终端类型", "网络类型"], axis_columns=["terminal", "network"],
                            stop_when="major_either", hit_definition="dropped=1")
                actions = iter([
                    request("compare_rate", sql="SELECT month AS period, session_id AS entity, dropped AS hit, "
                                "terminal AS a, network AS b FROM connection"),
                    request("test_factor", sample_id=1, axis="a", hypothesis="mix"),
                    request("test_factor", sample_id=1, axis="b", hypothesis="mix"),
                ])

                async def respond(messages, **kwargs):
                    if not kwargs["json_output"]:
                        return next(actions)
                    # 规划和审核的提示都可能提到任务。审核请求还包含待核对的证据。
                    payload = json.loads(messages[-1]["content"])
                    if "evidence" in payload:
                        self.assertTrue(payload["evidence"])
                        return APPROVED
                    self.assertIn("populations", payload)
                    return {"content": json.dumps(dict(decision="approve", task=task))}

                model = AsyncMock()
                model.chat.side_effect = respond
                agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog))
                result = await agent.run(QUESTION)
                self.assertEqual(grade_branch(result, swap), "", result.answer)
                self.assertEqual(result.evidence[0]["arguments"]["stop_when"], "major_mix")
                self.assertEqual(result.calls, 3 if swap else 2)


class AdaptiveEvalTests(unittest.TestCase):
    def test_wrong_claims_and_references_fail_even_with_correct_totals(self):
        case = next(c for c in CASES if c.key == "指定分组")
        rows = expected(case)[0]
        groups = [["东仓", 8, 2, 9, 1], ["北仓", 11, 2, 12, 8], ["南仓", 11, 2, 15, 2]]
        evidence = [
            dict(name="compare_rate", arguments=dict(direction="up", metric="超时率", axes=["仓库"]),
                 data=dict(columns=FIELDS, rows=rows[:2])),
            dict(name="test_factor", arguments=dict(sample_id=1, axis="a", hypothesis="within"),
                 data=dict(rows=groups)),
            dict(name="probe_driver", arguments=dict(test_id=2), data=dict(columns=FIELDS, rows=rows[2:])),
        ]
        answer = """2025-04 比 2025-03，超时率变化 +10.556 个百分点。[1]
期次 2025-03 · 样本数 30 · 命中数 6 · 剔除组 无 · 比率 20% [1]
期次 2025-04 · 样本数 36 · 命中数 11 · 剔除组 无 · 比率 30.556% [1]
按仓库检验组内比率变化，结果为与总变化同向。[2]
样本构成贡献 -0.114 个百分点，组内变化贡献 +10.669 个百分点。
同向贡献最大的组为 北仓，贡献 +15.556 个百分点。
剔除 北仓 后趋势反转。[3]
期次 2025-03 · 样本数 19 · 命中数 4 · 剔除组 北仓 · 比率 21.053% [3]
期次 2025-04 · 样本数 24 · 命中数 3 · 剔除组 北仓 · 比率 12.500% [3]
贡献按先改变样本构成、再改变组内比率计算。各维度不能相加，差异不能证明因果。"""
        result = SimpleNamespace(status="completed", answer=answer, evidence=evidence)
        self.assertEqual(grade(case, result), "")
        for old, new in [("2025-04 比 2025-03", "2025-03 比 2025-04"),
                         ("30.556%", "99.999%"), ("趋势反转", "趋势仍成立"), ("+10.669", "-97.654"),
                         ("+10.556", "-10.556"), ("-0.114", "-0.111"), ("+15.556", "+5.556"),
                         ("反转。[3]", "反转。[1]"), ("组为 北仓", "组为 东仓"), ("[2]", "[3]")]:
            with self.subTest(old=old):
                result.answer = answer.replace(old, new)
                self.assertTrue(grade(case, result))
        result.answer = answer.replace("30.556%", "30.56%")
        self.assertFalse(grade(case, result))
        # 模型给自己的标签和正文一起改错时仍须拒绝。
        for key, value, old, new in [("metric", "次月留存率", "超时率", "次月留存率"),
                                     ("axes", ["会员等级"], "仓库", "会员等级")]:
            previous = evidence[0]["arguments"][key]
            evidence[0]["arguments"][key] = value
            result.answer = answer.replace(old, new)
            self.assertTrue(grade(case, result))
            evidence[0]["arguments"][key] = previous
        result.answer = answer
        groups[0][-1] += 1
        self.assertTrue(grade(case, result))

    def test_score_needs_both_cited_facts_and_delivered_values(self):
        for case in CASES:
            for rows in expected(case):
                lines = [" · ".join(f"{k} {v}" for k, v in zip(FIELDS, row, strict=True)) for row in rows]
                message = "[1]\n" + "\n".join(lines)
                result = SimpleNamespace(status="completed", answer=message,
                                         evidence=[{"data": {"columns": FIELDS, "rows": rows}}])
                self.assertFalse(grade(case, result))
                for wrong in (message.replace("[1]", "[2]"), message.replace("命中数 ", "命中数 9", 1),
                              message.replace(lines[0], ""), message + "\n" + lines[0]):
                    result.answer = wrong
                    self.assertTrue(grade(case, result))
                result.answer = message
                result.evidence[0]["data"]["rows"] = rows[1:]
                self.assertTrue(grade(case, result))

    def test_clarification_needs_the_missing_field_and_no_evidence(self):
        case = next(c for c in CASES if c.missing)
        result = SimpleNamespace(status="needs_input", answer="请补充信息", evidence=[])
        self.assertTrue(grade(case, result))
        result.answer += case.missing
        self.assertFalse(grade(case, result))
        result.evidence.append({})
        self.assertTrue(grade(case, result))

    def test_comparison_requires_matching_conditions_and_counts_failed_costs(self):
        with TemporaryDirectory() as folder:
            base, other = (Path(folder) / s for s in ("base", "other"))
            records = [dict(arm="baseline", model="model", budget={"max_calls": 12}, trial=n, case=c.key,
                            question=c.question, dataset=hashlib.sha256(ddl(c.db).encode()).hexdigest(),
                            passed=True, error="", rejected=[], clarification=bool(c.missing),
                            status="stopped", reason="turn_limit", answer="",
                            wrong_release=False, seconds=n, tokens=n*100, calls=n, evidence=[])
                       for n in (1, 2) for c in CASES]

            def write(path, rows):
                path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

            for record, case in zip(records[:len(CASES)], CASES, strict=True):
                if case.missing:
                    record.update(status="needs_input", answer=case.missing)
                else:
                    rows = expected(case)[0]
                    lines = [" · ".join(f"{k} {v}" for k, v in zip(FIELDS, row, strict=True)) for row in rows]
                    record.update(status="completed", answer="[1]\n" + "\n".join(lines),
                                  evidence=[{"data": {"columns": FIELDS, "rows": rows}}])
            write(base, records)
            paired = [dict(r, arm="adaptive") for r in records]
            write(other, paired)
            summary = compare(base, other)["baseline"]
            self.assertEqual((summary["first_passed"], summary["always_passed"], summary["mean_tokens"]), (5, 0, 150))
            for invalid in [paired[:-1], paired + paired[:1],
                            [dict(paired[0], model="other"), *paired[1:]],
                            [dict(paired[0], dataset="other"), *paired[1:]]]:
                write(other, invalid)
                with self.assertRaises(ValueError):
                    compare(base, other)

class ExtraDimensionGradingTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_with_after_the_fact_dimension_passes_grader(self):
        # B3：带 test_dimension 证据的报告不应被判「引用关系不符」。
        import json
        from adaptive_cases import CASES, ddl
        from adaptive_grading import grade
        from check_unseen_db import build
        from app.olist.adaptive import adaptive_prompt, adaptive_registry
        from app.runtime.agent import Agent
        from tests.test_olist import APPROVED
        from tests.test_semantic import request

        case = CASES[0]
        with TemporaryDirectory() as folder:
            catalog = build(Path(folder), case.db, ddl(case.db))
            task = dict(metric="超时包裹占比", direction="up", periods=["2025-03", "2025-04"],
                        axes=["仓库"], axis_columns=["depot"],
                        hit_definition="每件停留严格超过48小时", probe_request="剔除重点组复查")
            sql = ("SELECT substr(deposited_month,1,7) AS period, parcel_id AS entity, "
                   "hours>48 AS hit, depot AS a FROM parcel JOIN dwell USING(parcel_id)")
            question = ("比较2025年4月和3月按入柜月统计的超时包裹占比，每件停留严格超过48小时才命中。"
                        "占比上升了吗？按仓库调查。剔除重点组复查。")
            model = AsyncMock()
            model.chat.side_effect = [
                {"content": json.dumps({"decision": "approve", "task": task}, ensure_ascii=False)},
                request("compare_rate", sql=sql),
                request("test_factor", sample_id=1, axis="a", hypothesis="mix"),
                request("test_dimension", sample_id=1, column="site"),
                request("probe_driver", test_id=2),
                {"content": "完成"}, APPROVED,
            ]
            agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog))
            result = await agent.run(question)
            self.assertEqual(result.status, "completed", result.answer)
            self.assertEqual(grade(case, result), "")

class Level3GradingTests(unittest.TestCase):
    def _result(self, **overrides):
        from types import SimpleNamespace
        evidence = [
            {"name": "compare_rate", "arguments": {"axes": ["区域", "渠道"]},
             "data": {"rows": [["2025-05", 40, 16, "无"], ["2025-06", 40, 28, "无"]]}},
            {"name": "test_factor", "arguments": {"sample_id": 1, "axis": "a"},
             "data": {"rows": [["东区", 20, 8, 20, 14], ["西区", 20, 8, 20, 14]]}},
            {"name": "test_dimension", "arguments": {"sample_id": 1, "column": "tier"},
             "data": {"rows": [["普通", 20, 8, 20, 10], ["金牌", 20, 8, 20, 18]]}},
        ]
        answer = ("2025-06 比 2025-05，按时交付订单占比变化 +30.000 个百分点。[1]\n"
                  "按事后追加维度 tier 检验，样本构成贡献 +0.000 个百分点，组内变化贡献 +30.000 个百分点。[2]")
        values = dict(status="completed", reason="answered", evidence=evidence, answer=answer)
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_level3_grade_accepts_correct_chain(self):
        from adaptive_grading import level3_grade
        self.assertEqual(level3_grade(self._result()), "")

    def test_level3_grade_requires_after_the_fact_dimension(self):
        from adaptive_grading import level3_grade
        result = self._result()
        result.evidence = result.evidence[:2]
        self.assertIn("缺少 test_dimension", level3_grade(result))
        result2 = self._result()
        result2.evidence = result2.evidence[:2] + [
            {"name": "test_dimension", "arguments": {"sample_id": 1, "column": "channel"},
             "data": {"rows": []}}]
        self.assertIn("tier", level3_grade(result2))

