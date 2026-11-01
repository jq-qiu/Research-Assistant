"""用实际 SQLite 文件和独立的图实例验证暂停、恢复、换表与重复确认。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from app.memory.session import Session
from app.models.client import ModelError
from app.models.usage import TokenUsage
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.runtime.checkpoint import open_checkpoint
from app.tools.analysis import Dataset, load_table
from app.tools.data_tools import SYSTEM_PROMPT, data_registry
from tests.goals import goal
from tests.test_semantic import DRAFT, RATE, decision, request


APPROVE = decision("approve", 1)
EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


class CheckpointTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.table = load_table(EXAMPLES / "segments.csv")
        self.missing = load_table(EXAMPLES / "missing_visits.csv")
        self.model = AsyncMock()

    def agent(self, *steps, table=None, session=None, hybrid=True, **limits):
        self.model.chat.side_effect = steps
        return Agent(self.model, data_registry(table or self.table, semantic_review=hybrid),
                     SYSTEM_PROMPT, Budget(**limits), session=session, checkpoint_dir=self.path)

    async def test_restart_on_new_file_and_replay(self):
        events = []
        paused = await self.agent(table=self.missing).run("七月", on_event=events.append)
        self.assertEqual((paused.status, paused.turns), ("needs_input", 0))
        same = await self.agent(table=self.missing).run(resume_id=paused.run_id, on_event=events.append)
        self.assertEqual(same.status, "needs_input")
        run = await self.agent(goal(), RATE, DRAFT, APPROVE).run(resume_id=paused.run_id, on_event=events.append)
        self.assertEqual(run.status, "completed")
        self.assertEqual(run.run_id, paused.run_id)
        self.assertEqual([e.seq for e in events], list(range(1, 1 + len(events))))
        self.assertIn("evidence.invalidated", [e.kind for e in events])
        self.assertEqual(await self.agent().run(resume_id=run.run_id), run)
        replay = [e async for e in self.agent().stream(resume_id=run.run_id)]
        self.assertEqual([e.kind for e in replay], ["checkpoint.replayed", "run.completed"])
        self.assertEqual(self.model.chat.await_count, 4)
        changed = await self.agent(table=self.missing).run(resume_id=run.run_id)
        self.assertEqual(changed.reason, "checkpoint_error")

    async def test_correction_replaces_stale_month_but_keeps_context(self):
        paused = await self.agent(goal("clarify", [])).run("只查8月整体转化率")
        run = await self.agent(goal(), RATE, DRAFT, APPROVE).run("说错了，改查7月", resume_id=paused.run_id)
        self.assertEqual(run.status, "completed")
        self.assertEqual(run.answer, "2026-07 整体转化率 4.6%（460 / 10000）")
        for index in (1, 4):
            material = json.loads(self.model.chat.await_args_list[index].args[0][-1]["content"])
            self.assertEqual(material["question"], "说错了，改查7月")
            self.assertIn("8月", str(material["history"]))

    async def test_month_add_remove_and_replace_retain_only_matching_evidence(self):
        for text, action, months in (
            ("再加上6月", "add", ["2026-06", "2026-07"]),
            ("改查6月", "replace", ["2026-06"]),
            ("去掉6月", "remove", ["2026-07"]),
        ):
            with self.subTest(text=text):
                removing = action == "remove"
                start = ["2026-06", "2026-07"] if removing else ["2026-07"]
                query = request("calculate_conversion_rate") if removing else RATE
                paused = await self.agent(goal(months=start), query, DRAFT, decision("clarify")).run(
                    "6、7月" if removing else "只看7月")
                new_plan = {"content": json.dumps({"mode": "overall", "months": months, "month_action": action})}
                additions = [] if removing else [request("calculate_conversion_rate", month="2026-06"), DRAFT]
                run = await self.agent(new_plan, *additions, APPROVE).run(text, resume_id=paused.run_id)
                self.assertEqual([line[:7] for line in run.answer.splitlines()], months)
                self.assertEqual(run.calls, 1 if removing else 2)

    async def test_repeat_confirmation_reuses_evidence_and_appends_once(self):
        events = []
        session = Session("追问", self.table.version, self.path / "session.db")
        paused = await self.agent(goal(), RATE, DRAFT, decision("clarify"), session=session).run("七月")
        self.assertEqual((paused.status, paused.calls), ("needs_input", 1))
        self.assertEqual(session.load(1), (0, []))
        run = await self.agent(goal(), APPROVE, session=session).run(
            "确认是整体", resume_id=paused.run_id, on_event=events.append)
        self.assertEqual((run.status, run.turns, run.calls), ("completed", 6, 1))
        self.assertIn("evidence.reused", [e.kind for e in events])
        repeat = await self.agent(session=session).run("确认是整体", resume_id=paused.run_id)
        self.assertEqual(run, repeat)
        self.assertEqual(session.load(1)[0], 1)
        self.assertEqual(self.model.chat.await_count, 6)

    async def test_new_dataset_never_reuses_old_calculations(self):
        paused = await self.agent(goal(), RATE, DRAFT, decision("clarify")).run("七月")
        new = Dataset("另一个数据版本", (("2026-07", "访客", 5, 1),), ())
        run = await self.agent(goal(), RATE, DRAFT, APPROVE, table=new).run(resume_id=paused.run_id)
        self.assertEqual((run.turns, run.calls, len(run.evidence)), (8, 2, 1))
        self.assertEqual(run.answer, "2026-07 整体转化率 20%（1 / 5）")
        self.assertNotIn("4.6%", str(self.model.chat.await_args_list[4:]))

    async def test_original_budget_and_verification_survive_restart(self):
        paused = await self.agent(goal(), RATE, DRAFT, decision("clarify"), max_turns=5).run("七月")
        denied = await self.agent(hybrid=False).run("确认", resume_id=paused.run_id)
        self.assertEqual(denied.reason, "checkpoint_error")
        run = await self.agent(goal(), max_turns=20).run("确认", resume_id=paused.run_id)
        self.assertEqual((run.reason, run.turns, run.calls), ("turn_limit", 5, 1))
        self.assertNotIn("4.6%", run.answer)

    async def test_failed_requests_keep_their_cost_and_sequence_on_resume(self):
        for limit in (3, 4):
            with self.subTest(limit=limit):
                events = []
                replies = iter([goal(), ModelError("截断"), RATE, APPROVE])

                async def reply(messages, *, on_usage, **kwargs):
                    on_usage(TokenUsage(9, 1, 10))
                    result = next(replies)
                    if isinstance(result, ModelError):
                        raise result
                    return result

                first = self.agent(max_turns=limit)
                first.model.chat.side_effect = reply
                failure = await first.run("七月", on_event=events.append)
                self.assertEqual((failure.reason, failure.turns, failure.usage.total_tokens), ("model_error", 2, 20))
                other = self.agent(max_turns=20)
                other.model.chat.side_effect = reply
                run = await other.run(resume_id=failure.run_id, on_event=events.append)
                self.assertEqual(run.reason, "turn_limit" if limit == 3 else "answered")
                self.assertEqual((run.turns, run.usage.total_tokens), (limit, 10 * limit))
                self.assertEqual([e.seq for e in events], list(range(1, len(events) + 1)))
                self.assertEqual([e.turn for e in events if e.kind == "model.usage"], list(range(1, limit + 1)))

    async def test_first_planner_failure_preserves_question_and_missing_usage(self):
        failure = await self.agent(ModelError("连接中断")).run("七月")
        self.assertEqual(failure.reason, "model_error")
        run = await self.agent(goal(), RATE, DRAFT, APPROVE).run(resume_id=failure.run_id)
        self.assertEqual((run.status, run.turns, run.usage.missing_turns), ("completed", 5, 5))
        self.assertIn("七月", str(self.model.chat.await_args_list[1].args))

    async def test_unknown_id_and_parallel_writer(self):
        with self.assertRaises(ValueError):
            await self.agent().run(resume_id="../invalid")
        self.assertEqual((await self.agent().run(resume_id="a" * 32)).reason, "checkpoint_error")
        paused = await self.agent(table=self.missing).run("七月")
        async with open_checkpoint(self.path, paused.run_id, True):
            another = await self.agent().run(resume_id=paused.run_id)
            self.assertEqual(another.reason, "checkpoint_error")
            self.assertIn("其他进程", another.answer)
        self.model.chat.assert_not_awaited()
