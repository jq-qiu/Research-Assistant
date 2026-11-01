"""分离进程间保留的问答和每次运行重新产生的分析证据。"""

import asyncio
import io
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import AsyncMock, patch

from app import __main__ as cli
from app.context.history import recent_messages
from tests.goals import goal
from app.memory.session import Session, SessionError
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.tools.analysis import load_table
from app.tools.data_tools import SYSTEM_PROMPT, data_registry


CSV = Path(__file__).resolve().parents[2] / "examples" / "segments.csv"
APPROVAL = {"content": '{"decision":"approve","evidence_ids":[1]}'}


def calculate(month: str) -> dict:
    return {"tool_calls": [{
        "id": "a", "type": "function",
        "function": {"name": "calculate_conversion_rate", "arguments": json.dumps({"month": month})},
    }]}


class SessionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "local" / "sessions.sqlite3"
        self.table = load_table(CSV)
        self.session = Session("转化率", self.table.version, self.path)
        self.model = AsyncMock()

    def test_working_memory_is_scoped_to_the_latest_successful_exchange(self):
        memory = {"mode": "decline", "target": "2018-07"}
        self.session.append(0, "one", "问", "答", memory)
        self.session.append(0, "one", "问", "答", dict(reversed(memory.items())))
        with self.assertRaises(SessionError):
            self.session.append(0, "one", "问", "答", {"mode": "sql"})
        self.assertEqual(self.session.read(1), (1, [("问", "答")], memory))
        with self.assertRaises(SessionError):
            Session(self.session.name, "其他数据", self.path).read(2)
        self.assertEqual(Session("另一会话", self.table.version, self.path).read(1), (0, [], {}))
        self.session.append(1, "two", "换个话题", "新回答")
        self.assertEqual(self.session.read(2)[2], {})

    def test_memory_failure_rolls_back_exchange(self):
        self.session.load(1)
        db = sqlite3.connect(self.path, autocommit=True)
        self.addCleanup(db.close)
        db.execute("""CREATE TRIGGER reject_insert BEFORE INSERT ON working_memory
                      BEGIN SELECT RAISE(ABORT,'拒绝写入'); END""")
        with self.assertRaises(SessionError):
            self.session.append(0, "one", "问", "答", {"mode": "decline"})
        self.assertEqual(self.session.read(1), (0, [], {}))

    def agent(self, **limits):
        return Agent(self.model, data_registry(self.table), SYSTEM_PROMPT,
                     Budget(**limits), session=self.session)

    async def cli_run(self, *args, csv=CSV):
        output = io.StringIO()
        argv = ["app", "--jsonl", "--csv", str(csv), *args]
        with (patch.object(cli, "SESSION_DB", self.path), patch("sys.argv", argv),
              patch.object(cli, "ModelClient") as client, redirect_stdout(output)):
            client.return_value.__aenter__.return_value = self.model
            code = await cli.main()
        return code, [json.loads(line) for line in output.getvalue().splitlines()]

    async def test_cli_does_not_persist_without_session(self):
        self.model.chat.side_effect = [goal(), calculate("2026-07"), {"content": "4.6%"}]
        code, events = await self.cli_run("--verification", "rules", "七月")
        self.assertEqual(code, 0)
        self.assertEqual(self.model.chat.await_count, 3)
        self.assertFalse(self.path.exists())
        self.assertNotIn("session.loaded", [event["kind"] for event in events])

    async def test_trace_is_correlated_but_excludes_conversation_and_arguments(self):
        trace = self.path.parent.parent / "test.trace.jsonl"
        call = calculate("2026-07")
        call["tool_calls"][0]["id"] = "外部标识"
        self.model.chat.side_effect = [goal(), call, {"content": "私有回答"}, APPROVAL]
        code, events = await self.cli_run("--session", "内部", "--trace", str(trace), "机密问题")
        self.assertEqual(code, 0)
        content = trace.read_text(encoding="utf-8")
        lines = [json.loads(line) for line in content.splitlines()]
        self.assertEqual([(row["kind"], row["seq"], row["run_id"]) for row in lines],
                         [(row["kind"], row["seq"], row["run_id"]) for row in events])
        for private in ("机密问题", "内部", "私有回答", "外部标识", "2026-07", "4.6%"):
            self.assertNotIn(private, content)
        self.assertEqual([row["data"]["stage"] for row in lines if row["kind"] == "model.succeeded"],
                         ["planner", "agent", "agent", "verifier"])
        self.assertNotIn("evidence_ids", content)
        tool = next(row["data"] for row in lines if row["kind"] == "tool.succeeded")
        self.assertGreater(tool["result_chars"], 0)
        self.assertGreaterEqual(tool["duration_ms"], 0)
        self.assertEqual(tool["tool_index"], 1)
        self.assertIn("usage", lines[-1]["data"])
        with self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()):
            await self.cli_run("--trace", str(trace), "不会覆盖")
        self.assertEqual(content, trace.read_text(encoding="utf-8"))

    async def test_followup_restores_only_completed_pairs_and_recomputes(self):
        self.model.chat.side_effect = [
            goal(), calculate("2026-07"), {"content": "4.6%", "reasoning_content": "内部推理"}, APPROVAL,
            goal(months=["2026-06"]), calculate("2026-06"), {"content": "8.4%"}, APPROVAL,
        ]
        first, events = await self.cli_run("--session", "转化率", "七月")
        second, resumed = await self.cli_run("--session", "转化率", "上个月呢")
        self.assertEqual((first, second), (0, 0))
        self.assertNotEqual(events[0]["run_id"], resumed[0]["run_id"])
        self.assertEqual(resumed[1]["data"], {"session": "转化率", "revision": 1, "history_pairs": 1})
        self.assertEqual(self.model.chat.await_args_list[5].args[0][1:], [
            {"role": "user", "content": "七月"},
            {"role": "assistant", "content": "2026-07 整体转化率 4.6%（460 / 10000）"},
            {"role": "user", "content": "上个月呢"},
        ])
        material = json.loads(self.model.chat.await_args_list[7].args[0][1]["content"])
        self.assertEqual(material["history"], self.model.chat.await_args_list[5].args[0][1:-1])
        self.assertEqual(material["question"], "上个月呢")
        self.assertNotIn("2026-07", str(material["evidence"]))
        self.assertEqual(resumed[-1]["data"]["calls"], 1)
        self.assertEqual(self.session.load(1), (2, [("上个月呢", "2026-06 整体转化率 8.4%（840 / 10000）")]))
        other = Session("另一会话", self.table.version, self.path)
        self.assertEqual(other.load(4), (0, []))

    async def test_different_contents_blocked_before_model_call(self):
        self.session.append(0, "old", "七月", "4.6%")
        edited = self.path.parent / "changed.csv"
        edited.write_bytes(CSV.read_bytes() + b"\n")
        code, events = await self.cli_run("--session", "转化率", "上个月呢", csv=edited)
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]["data"]["reason"], "session_error")
        self.assertNotIn("4.6%", str(events))
        self.model.chat.assert_not_awaited()

    async def test_old_answer_cannot_replace_evidence_or_save_failed_question(self):
        self.session.append(0, "old", "七月", "4.6%")
        self.model.chat.side_effect = [goal(), {"content": "4.6%"}]
        run = await self.agent().run("再算一次")
        self.assertEqual(run.reason, "no_evidence")
        self.assertFalse(run.evidence)
        self.model.chat.side_effect = [goal(), calculate("2026-07")]
        stopped = await self.agent(max_turns=2).run("未完成")
        self.assertEqual(stopped.reason, "turn_limit")
        self.assertEqual(self.session.load(4), (1, [("七月", "4.6%")]))

    async def test_stale_writer_never_announces_completion(self):
        async def decide(messages, **options):
            if options["json_output"]:
                return APPROVAL if "report" in json.loads(messages[-1]["content"]) else goal(months=["2026-06"])
            if messages[-1]["role"] == "user":
                self.session.append(0, "other", "抢先提交", "已完成")
                return calculate("2026-06")
            return {"content": "过期的回答"}

        self.model.chat.side_effect = decide
        events = [event async for event in self.agent().stream("六月")]
        self.assertEqual([e.kind for e in events if e.kind.startswith("run.")], ["run.started", "run.failed"])
        self.assertEqual(events[-1].data["reason"], "session_error")
        self.assertEqual(self.session.load(4), (1, [("抢先提交", "已完成")]))

    async def test_cancel_before_commit_never_writes(self):
        self.model.chat.side_effect = [goal(), calculate("2026-07"), {"content": "完成"}, APPROVAL]
        events = []

        def publish(event):
            events.append(event.kind)
            if event.kind == "verification.passed":
                # 回调处于图节点的子任务中，取消调用方持有的整次运行。
                task.cancel()

        task = asyncio.create_task(self.agent().run("七月", on_event=publish))
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(events[-1], "run.cancelled")
        self.assertEqual(self.session.load(1), (0, []))

    async def test_cancel_during_commit_waits_for_truthful_terminal_event(self):
        for conflict in (False, True):
            with self.subTest(conflict=conflict):
                started, release = Event(), Event()
                events = []
                self.model.chat.side_effect = [goal(), calculate("2026-07"), {"content": "完成"}, APPROVAL]
                original = Session.append
                session = Session(str(conflict), self.table.version, self.path)

                def write(target, *args):
                    started.set()
                    if not release.wait(10):
                        raise RuntimeError("未放行")
                    if conflict:
                        original(target, 0, "other", "另一问", "另一答")
                    original(target, *args)

                agent = Agent(self.model, data_registry(self.table), SYSTEM_PROMPT, session=session)
                with patch.object(Session, "append", write):
                    task = asyncio.create_task(agent.run("七月", on_event=events.append))
                    try:
                        self.assertTrue(await asyncio.to_thread(started.wait, 5))
                        for _ in range(2):
                            task.cancel()
                            await asyncio.sleep(0)
                        self.assertFalse(task.done())
                        self.assertFalse(any(e.kind == "run.cancelled" for e in events))
                    finally:
                        release.set()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                self.assertEqual(events[-1].kind, "run.failed" if conflict else "run.completed")
                expected = ("另一问", "另一答") if conflict else ("七月", events[-1].data["answer"])
                self.assertEqual(session.load(1), (1, [expected]))

    def test_same_run_and_same_content_is_idempotent(self):
        self.session.append(0, "one", "问", "答")
        self.session.append(0, "one", "问", "答")
        with self.assertRaises(SessionError):
            self.session.append(0, "one", "问", "不同答")
        self.assertEqual(self.session.load(1), (1, [("问", "答")]))

    def test_recent_history_is_contiguous_and_chronological(self):
        pairs = [("三", "丙"), ("二", "乙"), ("一", "甲")]
        self.assertEqual([m["content"] for m in recent_messages(pairs, 5)], ["二", "乙", "三", "丙"])
        self.assertEqual(recent_messages([("长问题", "长回答"), *pairs], 4), [])

    async def test_oversized_history_keeps_scope_and_recomputes(self):
        self.session.append(0, "long", "旧问题" * 3000, "2026-07 整体转化率 4.6%（460 / 10000）\n额外内容")
        events = []
        self.model.chat.side_effect = [goal(months=["2026-06"]), calculate("2026-06"), {"content": "完成"}, APPROVAL]
        run = await self.agent().run("那上个月呢", on_event=events.append)
        self.assertEqual(run.status, "completed")
        self.assertIn("2026-06", run.answer)
        self.assertIn("history.truncated", [e.kind for e in events])
        for turn in self.model.chat.await_args_list:
            messages = str(turn.args[0])
            self.assertIn("2026-07", messages)
            self.assertNotIn("旧问题", messages)
            self.assertNotIn("4.6%", messages)
            self.assertNotIn("额外内容", messages)
        history = json.loads(self.model.chat.await_args_list[0].args[0][-1]["content"])["history"]
        self.assertIn("2026-07", history[1]["content"])

    async def test_unavailable_scope_never_uses_an_older_turn(self):
        self.session.append(0, "old", "上次", "2026-06 整体转化率 8.4%（840 / 10000）")
        self.session.append(1, "huge", "长" * 6001, "无法还原")
        run = await self.agent().run("上个月呢")
        self.assertEqual((run.status, run.reason), ("needs_input", "history_limit"))
        self.model.chat.assert_not_awaited()

    def test_concurrent_writers_report_one_conflict(self):
        ready = Barrier(2, timeout=5)

        def submit(name):
            revision, _ = self.session.load(4)
            ready.wait()
            try:
                self.session.append(revision, name, name, "回答")
            except SessionError as exc:
                self.assertIn("已有新回答", str(exc))
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            saved = list(pool.map(submit, ["甲", "乙"]))
        self.assertEqual(sum(saved), 1)
        self.assertEqual(self.session.load(4)[0], 1)
