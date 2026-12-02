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
from check_adaptive import FIELDS, grade
from check_branching import QUESTION, database, grade as grade_branch
from check_unseen_db import build
from compare_adaptive import compare


class BranchReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_script_stops_at_different_steps_on_real_queries(self):
        for swap in (False, True):
            with self.subTest(swap=swap), TemporaryDirectory() as folder:
                catalog = build(Path(folder), "connections", database(swap))
                # 两份数据使用同一段模型回复，是否发起第三次查询由实际聚合结果决定。
                actions = iter([
                    request("compare_rate", metric="断开比例", direction="up", periods=["2025-01", "2025-02"],
                            axes=["终端类型", "网络类型"], stop_when="major_mix",
                            sql="SELECT month AS period, session_id AS entity, dropped AS hit, "
                                "terminal AS a, network AS b FROM connection"),
                    request("test_factor", sample_id=1, axis="a", hypothesis="mix"),
                    request("test_factor", sample_id=1, axis="b", hypothesis="mix"),
                ])

                async def respond(messages, **kwargs):
                    return APPROVED if kwargs["json_output"] else next(actions)

                model = AsyncMock()
                model.chat.side_effect = respond
                agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog))
                result = await agent.run(QUESTION)
                self.assertEqual(grade_branch(result, swap), "", result.answer)
                self.assertEqual(result.calls, 3 if swap else 2)


class AdaptiveEvalTests(unittest.TestCase):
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
                            passed=n == 1, error="" if n == 1 else "停止", rejected=[], clarification=bool(c.missing),
                            wrong_release=False, seconds=n, tokens=n*100, calls=n, evidence=[])
                       for n in (1, 2) for c in CASES]

            def write(path, rows):
                path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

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
