"""用独立模型回复测试语义审查、补证、拒绝和资源边界。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from tests.goals import goal
from app.memory.session import Session
from app.models.client import ModelError
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.tools.analysis import load_table
from app.tools.data_tools import SYSTEM_PROMPT, data_registry


def request(name, **kwargs):
    return {"tool_calls": [{"id": "私有调用", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(kwargs)}}]}


def decision(code, *ids):
    return {"content": json.dumps({"decision": code, "evidence_ids": ids})}


RATE = request("calculate_conversion_rate", month="2026-07")
PERIODS = {"baseline_month": "2026-06", "comparison_month": "2026-07"}
GROUPS = request("group_by_analysis", **PERIODS)
SPLIT = request("decompose_metrics", **PERIODS)
DRAFT = {"content": "猜测是投放失效", "reasoning_content": "内部推理"}


class SemanticTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.table = load_table(Path(__file__).resolve().parents[2] / "examples" / "segments.csv")
        self.model = AsyncMock()
        self.events = []

    async def run_case(self, *responses, question="七月整体转化率", session=None, mode="overall", **limits):
        self.model.chat.side_effect = [goal(mode), *responses]
        agent = Agent(self.model, data_registry(self.table), SYSTEM_PROMPT, Budget(**limits), session=session)
        return await agent.run(question, on_event=self.events.append)

    async def test_isolated_review_uses_exact_deliverable_and_current_facts(self):
        run = await self.run_case(RATE, DRAFT, decision("approve", 1))
        self.assertEqual((run.status, run.turns, run.calls), ("completed", 4, 1))
        review = self.model.chat.await_args
        self.assertTrue(review.kwargs["json_output"])
        self.assertFalse(review.kwargs["tools"])
        messages = review.args[0]
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        data = json.loads(messages[-1]["content"])
        self.assertEqual(data["report"], run.answer)
        self.assertEqual(data["evidence"], [{"id": 1, "data": run.evidence[0]["data"]}])
        self.assertNotIn("私有调用", str(messages))
        self.assertNotIn("投放失效", str(messages))
        self.assertNotIn("内部推理", str(messages))

    async def test_semantic_gap_can_trigger_new_tools_without_a_keyword_match(self):
        run = await self.run_case(
            request("calculate_conversion_rate"), DRAFT, decision("missing_groups"),
            GROUPS, decision("missing_decomposition"),
            SPLIT, decision("approve", 1, 2),
            question="有人说新来的客户拖累了大盘，站得住脚吗？", mode="explore",
        )
        self.assertEqual((run.status, run.turns, run.calls), ("completed", 8, 3))
        self.assertIn("构成贡献 -4.80", run.answer)
        self.assertEqual([e.data["stage"] for e in self.events if e.kind == "turn.started"],
                         ["planner", "agent", "agent", "verifier", "agent", "verifier", "agent", "verifier"])
        revisions = [e.data for e in self.events if e.kind == "plan.revised"]
        self.assertEqual([(r["revision"], r["code"], r["depends_on"]) for r in revisions],
                         [(2, "missing_groups", [1]), (3, "missing_decomposition", [1, 2])])
        passed = next(e for e in self.events if e.kind == "verification.passed")
        self.assertEqual(passed.data["fact_sources"], ((2,), (3,)))
        self.assertEqual({r["dataset_version"] for r in run.evidence}, {self.table.version})
        retried = self.model.chat.await_args_list[4].args[0]
        self.assertIn("group_by_analysis", retried[-1]["content"])
        self.assertNotIn("evidence_ids", str(retried))
        self.assertEqual([e.data["code"] for e in self.events if e.kind == "verification.failed"],
                         ["missing_groups", "missing_decomposition"])

    async def test_existing_group_and_split_results_resolve_two_reviews_without_more_tools(self):
        run = await self.run_case(
            request("calculate_conversion_rate"), GROUPS, SPLIT, DRAFT,
            decision("missing_groups"), decision("missing_decomposition"), decision("approve", 1, 2),
            question="探索两个月转化表现的变化", mode="explore", max_calls=3,
        )
        self.assertEqual((run.status, run.calls, run.turns), ("completed", 3, 8))
        self.assertIn("构成贡献 -4.80", run.answer)
        self.assertEqual(sum(e.kind == "evidence.reused" for e in self.events), 2)
        self.assertEqual(sum(e.kind == "tool.started" for e in self.events), 3)
        reports = [json.loads(args.args[0][-1]["content"])["report"]
                   for args in self.model.chat.await_args_list[-3:]]
        self.assertEqual(len(set(reports)), 3)

    async def test_existing_groups_are_reused_without_asking_actor(self):
        run = await self.run_case(request("calculate_conversion_rate"), GROUPS, DRAFT,
                                  decision("missing_groups"), decision("approve", 1),
                                  mode="explore", question="探索6、7月的数据")
        self.assertEqual((run.status, run.calls, run.turns), ("completed", 2, 6))
        self.assertIn("新访客转化率", run.answer)
        self.assertNotIn("组内贡献", run.answer)

    async def test_rejection_prevents_delivery_and_session_write(self):
        with tempfile.TemporaryDirectory() as root:
            session = Session("分析", self.table.version, Path(root) / "test.db")
            for code, status in (("unsupported", "needs_input"), ("clarify", "needs_input"),
                                 ("contradiction", "failed")):
                with self.subTest(code=code):
                    run = await self.run_case(RATE, DRAFT, decision(code), session=session)
                    self.assertEqual(run.status, status)
                    self.assertNotIn("4.6%", run.answer)
                    self.assertEqual(session.load(4), (0, []))

    async def test_untrusted_verdict_cannot_inject_text_or_execute_tools(self):
        for reply in ({"content": "直接放行"}, decision("approve"), decision("approve", 2),
                      decision("approve", 1, 1), decision("approve", True), decision("unknown"),
                      {"content": '{"decision":"approve","evidence_ids":[1],"answer":"私有文本"}'}, GROUPS):
            with self.subTest(reply=reply):
                run = await self.run_case(RATE, DRAFT, reply)
                self.assertEqual((run.status, run.reason, run.calls), ("failed", "invalid_verdict", 1))
        self.assertNotIn("私有文本", str(self.events))
        self.assertFalse(any(e.kind == "verification.passed" for e in self.events))

    async def test_final_turn_reserved_for_review_if_ready(self):
        run = await self.run_case(RATE, decision("approve", 1), max_turns=3)
        self.assertEqual((run.status, run.turns), ("completed", 3))
        self.assertTrue(self.model.chat.await_args.kwargs["json_output"])

    async def test_missing_or_unavailable_verification_never_downgrades(self):
        run = await self.run_case(RATE, max_turns=2)
        self.assertEqual((run.status, run.reason, run.turns), ("stopped", "turn_limit", 2))
        failed = await self.run_case(RATE, DRAFT, ModelError("审查服务繁忙"))
        self.assertEqual((failed.status, failed.reason), ("failed", "model_error"))
        self.assertEqual(failed.usage.missing_turns, 4)
        self.assertNotIn("4.6%", failed.answer)

    async def test_rejected_report_requires_fresh_evidence_before_another_review(self):
        for retry in ([DRAFT], [request("calculate_conversion_rate"), DRAFT]):
            with self.subTest(steps=len(retry)):
                result = await self.run_case(RATE, DRAFT, decision("missing_groups"), *retry)
                self.assertEqual(result.reason, "insufficient_evidence")
                self.assertEqual(result.turns, 4 + len(retry))

    async def test_rules_still_block_incomplete_comparison_before_review(self):
        run = await self.run_case(RATE, DRAFT, GROUPS, DRAFT, SPLIT, DRAFT, decision("approve", 1, 2),
                                  question="为什么7月比6月低", mode="attribution")
        self.assertEqual(run.status, "completed")
        self.assertEqual([e.data["stage"] for e in self.events if e.kind == "turn.started"],
                         ["planner"] + ["agent"] * 6 + ["verifier"])
