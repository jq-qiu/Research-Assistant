"""通用分析评测的正反例和分母测试。所有模型响应均在本地模拟。"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from benchmark_general import count_retries, grade, main, run_case, summarize
from check_general import LATE, ROOT
from general_cases import CASES, scripted_model
from app.models.client import ModelError
from app.models.usage import TokenUsage
from app.runtime.agent import Agent
from app.runtime.events import Event
from app.tools.general import GENERAL_PROMPT, general_registry
from app.tools.tabular import load_csv
from tests.test_semantic import decision, request


BY_KEY = {case.key: case for case in CASES}


class BenchmarkTests(unittest.IsolatedAsyncioTestCase):
    async def test_replay_does_not_contact_model_or_overwrite_results(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.json"
            args = ["eval", "--out", str(output)]
            with patch("sys.argv", args), patch("benchmark_general.ModelClient") as client, redirect_stdout(io.StringIO()):
                self.assertEqual(await main(), 0)
                raw = output.read_text(encoding="utf-8")
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    await main()
                self.assertEqual(output.read_text(encoding="utf-8"), raw)
                client.assert_not_called()
        report = json.loads(raw)
        self.assertEqual(report["mode"], "replay")
        self.assertNotIn("for r in rows", raw)
        self.assertNotIn("A001", raw)
        s = report["summary"]
        self.assertEqual(s["tasks"]["passed"], 10)
        self.assertEqual(s["references"]["total"], 6)
        self.assertEqual(s["numbers"]["total"], 6)
        self.assertEqual(s["recovery"], {"passed": 1, "total": 1, "rate": 1})
        self.assertIsNone(s["known_tokens"])
        self.assertIsNone(s["mean_tokens"])
        recovery = next(r for r in report["results"] if r["case"] == "recovery")
        self.assertTrue(recovery["fault_injected"])
        self.assertEqual(recovery["tool_errors"], [])
        self.assertEqual(recovery["tool_retries"], 1)
        self.assertEqual(recovery["sources"], [[1]])

    async def test_correct_number_does_not_excuse_missing_or_stale_references(self):
        case = BY_KEY["tickets"]
        table = load_csv(ROOT / "examples" / case.csv, filters=case.filters)
        events = []
        result = await Agent(scripted_model(case), general_registry(table), GENERAL_PROMPT).run(
            case.question, on_event=events.append)
        self.assertFalse(grade(case, result, events, table.version)["issues"])
        for bad_result, audit, version in [
            (result, [], table.version), (result, events, "stale"),
            (replace(result, answer=result.answer.replace("证据 1", "证据 10")), events, table.version),
            (replace(result, answer=result.answer.replace("[2]", "[1]")), events, table.version),
        ]:
            checks = grade(case, bad_result, audit, version)
            self.assertTrue(checks["numeric_ok"])
            self.assertFalse(checks["references_ok"])
            self.assertTrue(checks["issues"])
        wrong = replace(result, answer=result.answer.replace("81.82%", "71.82%"))
        self.assertFalse(grade(case, wrong, events, table.version)["numeric_ok"])

    async def test_failure_is_not_clarification_and_is_not_removed_from_denominator(self):
        async def error(*args, on_usage, **kwargs):
            on_usage(TokenUsage(10, 2, 12))
            raise ModelError("模拟模型服务失败")

        model = AsyncMock()
        model.chat.side_effect = error
        rows = [await run_case(BY_KEY[k], model, 1) for k in ("missing_value", "count")]
        self.assertTrue(all(not row["passed"] and row["answer"] is None for row in rows))
        stats = summarize(rows)
        self.assertEqual(stats["tasks"], {"passed": 0, "total": 2, "rate": 0})
        self.assertEqual(stats["numbers"]["total"], 1)
        self.assertEqual(stats["model_errors"], 2)
        self.assertIsNone(stats["recovery"]["rate"])
        self.assertEqual(stats["mean_tokens"], 12)
        self.assertEqual(stats["known_tokens"], 24)
        question = BY_KEY["ambiguous"]
        rows.append(await run_case(question, scripted_model(question), 1))
        partial = summarize(rows)
        self.assertIsNone(partial["mean_tokens"])
        self.assertGreater(partial["missing_usage_turns"], 0)
        self.assertEqual(partial["known_tokens"], 24)
        self.assertIsNone(summarize(rows[-1:])["numbers"]["rate"])
        interrupted = await run_case(BY_KEY["recovery"], model, 1)
        self.assertFalse(interrupted["passed"] or interrupted["fault_injected"])
        self.assertIsNone(interrupted["recovered"])

    async def test_correct_answer_after_cosmetic_change_is_not_a_rewrite(self):
        model = AsyncMock()
        model.chat.side_effect = [
            request("profile_csv"),
            request("execute_python", purpose="平均逾期小时数", code=LATE),
            request("execute_python", purpose="平均逾期小时数", code="# 只改注释\n" + LATE),
            {"content": "完成"}, decision("approve", 1),
        ]
        row = await run_case(BY_KEY["recovery"], model, 1)
        self.assertTrue(row["numeric_ok"] and row["references_ok"] and row["fault_injected"])
        self.assertFalse(row["recovered"])
        self.assertFalse(row["passed"])

    async def test_false_clarification_for_numeric_task_fails(self):
        model = AsyncMock()
        model.chat.side_effect = [request("profile_csv"), request("clarify_csv")]
        row = await run_case(BY_KEY["count"], model, 1)
        self.assertFalse(row["passed"] or row["numeric_ok"] or row["references_ok"])
        self.assertNotIn("needs_input", row["tool_errors"])

    def test_concurrent_attempts_and_cached_responses_are_not_retries(self):
        def event(turn, kind, code="bad_request"):
            return Event("case", 1, turn, 0, "tool." + kind, {"name": "aggregate_csv", "code": code})
        events = [event(1, "failed"), event(1, "started"), event(2, "reused")]
        self.assertEqual(count_retries(events), 0)
        events.extend([event(3, "started"), event(3, "failed", "needs_input"), event(4, "started")])
        self.assertEqual(count_retries(events), 1)
