"""离线验证协议、调度、限额与错误路径，不需要模型密钥。"""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock

from app.models.client import ModelError
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.runtime.policy import Policy
from app.tools.base import Arguments, Output, Tool
from app.tools.registry import ToolRegistry


class Params(Arguments):
    value: int


def call(identifier, args='{"value":1}', name="read"):
    return {"id": identifier, "type": "function", "function": {"name": name, "arguments": args}}


def batch(*calls):
    return {"role": "assistant", "content": None, "tool_calls": list(calls),
            "reasoning_content": "内部内容不可进入输出"}


FINAL = {"role": "assistant", "content": "分析完成"}


class RuntimeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.model = AsyncMock()
        self.read = AsyncMock(return_value=Output("计算完成", {"result": 1}))
        self.registry = ToolRegistry(Tool("read", "读数据", Params, self.read))
        self.events = []

    async def run_case(self, *messages, policy=Policy(), **limits):
        self.model.chat.side_effect = messages
        agent = Agent(self.model, self.registry, "系统提示", Budget(**limits), policy)
        return await agent.run("测试问题", on_event=self.events.append)

    async def test_mixed_plan_keeps_model_deciding(self):
        from app.runtime.loop import RunGraph, Progress
        from app.runtime.state import State

        state = State([{"role": "system", "content": "s"}, {"role": "user", "content": "q"}], lambda e: None)
        runner = RunGraph(state, self.model, self.registry, Policy(), Budget())
        runner.progress = Progress("q", [])
        runner.progress.steps = [
            {"id": "s1", "tool": "read", "arguments": {"value": 1}, "status": "ready"},
            {"id": "s2", "tool": "read", "status": "ready"},
        ]
        self.assertFalse(runner.prepared())
        runner.progress.steps = [
            {"id": "s1", "tool": "read", "arguments": {"value": 1}, "status": "ready"},
            {"id": "s2", "tool": "read", "arguments": {"value": 2}, "status": "ready"},
        ]
        self.assertTrue(runner.prepared())
        runner.progress.steps = [{"id": "s3", "tool": None, "status": "ready"}]
        self.assertFalse(runner.prepared())

    def test_folded_tool_message_keeps_evidence_id(self):
        from app.context.history import fold_tool_messages
        msgs = [
            {"role": "system", "content": "s"},
            {"role": "tool", "content": json.dumps({"ok": True, "evidence_id": 7, "data": {"x": "x" * 300}})},
        ]
        out = fold_tool_messages(msgs, 80)
        payload = json.loads(out[1]["content"])
        self.assertEqual(payload["evidence_id"], 7)
        self.assertIn("7", payload["summary"])
        self.assertNotIn("xxxx", out[1]["content"])

    async def test_large_tool_results_fold_oldest_first(self):
        self.read.return_value = Output("计算完成", {"result": "x" * 400})
        result = await self.run_case(batch(call("a", '{"value":1}')), batch(call("b", '{"value":2}')),
                                     batch(call("c", '{"value":3}')), FINAL,
                                     max_context_chars=600, max_calls=6)
        self.assertEqual(result.status, "completed")
        last_messages = self.model.chat.await_args_list[-1].args[0]
        tool_messages = [m for m in last_messages if m["role"] == "tool"]
        self.assertEqual(len(tool_messages), 3)
        # 最早的两条被折叠，最近一条保持完整内容。
        self.assertIn("较早的工具结果已折叠", tool_messages[0]["content"])
        self.assertNotIn("较早的工具结果已折叠", tool_messages[-1]["content"])
        self.assertIn("xxxx", tool_messages[-1]["content"])
        # 证据本身不被折叠。
        self.assertEqual(len(result.evidence), 3)
        self.assertEqual(result.evidence[0]["data"]["result"], "x" * 400)

    def test_duplicate_registration_rejected(self):
        with self.assertRaises(ValueError):
            self.registry.register(Tool("read", "另一个工具", Params, self.read))

    async def test_model_decides_and_receives_matching_results(self):
        result = await self.run_case(batch(call("a")), FINAL, max_tokens=300)
        self.assertEqual((result.status, result.turns, result.calls), ("completed", 2, 1))
        self.assertEqual(result.evidence[0]["arguments"], {"value": 1})
        first, second = self.model.chat.await_args_list
        self.assertEqual(first.kwargs["max_tokens"], 300)
        self.assertFalse(first.kwargs["tools"][0]["function"]["parameters"]["additionalProperties"])
        self.assertEqual([m["role"] for m in first.args[0]], ["system", "user"])
        history = second.args[0]
        self.assertEqual([m["role"] for m in history], ["system", "user", "assistant", "tool"])
        self.assertNotIn("reasoning_content", history[2])
        self.assertEqual(history[3]["tool_call_id"], "a")
        self.assertEqual(json.loads(history[3]["content"])["data"], {"result": 1})
        self.assertEqual([e.seq for e in self.events], list(range(1, len(self.events) + 1)))
        self.assertEqual({e.run_id for e in self.events}, {result.run_id})
        self.assertNotIn("内部内容", str(self.events))
        self.assertEqual(self.events[-1].kind, "run.completed")

    async def test_invalid_arguments_are_correctable_and_not_echoed(self):
        result = await self.run_case(
            batch(call("a", "{"), call("b", '{"value":"1"}'),
                  call("c", '{"value":1,"path":"私有文件"}')),
            batch(call("d")), FINAL,
        )
        self.assertEqual(result.status, "completed")
        self.read.assert_awaited_once()
        replies = self.model.chat.await_args_list[1].args[0][-3:]
        self.assertEqual([r["tool_call_id"] for r in replies], ["a", "b", "c"])
        self.assertTrue(all(json.loads(r["content"])["error"] == "invalid_arguments" for r in replies))
        self.assertNotIn("私有文件", str(self.events) + str(replies))

    async def test_denied_unregistered_and_write_calls_never_run(self):
        blocked = AsyncMock()
        self.registry.register(Tool("modify", "写入", Params, blocked, read_only=False))
        self.registry.register(Tool("private", "未授权", Params, blocked))
        result = await self.run_case(
            batch(call("a", name="modify"), call("b", name="missing"), call("c", name="private")),
            FINAL, policy=Policy(frozenset({"modify", "read"})),
        )
        self.assertEqual(result.reason, "no_evidence")
        self.assertNotEqual(result.answer, FINAL["content"])
        blocked.assert_not_awaited()
        self.read.assert_not_awaited()
        schemas = self.model.chat.await_args_list[0].kwargs["tools"]
        self.assertEqual([s["function"]["name"] for s in schemas], ["read"])
        self.assertEqual([e.data["code"] for e in self.events if e.kind == "tool.failed"],
                         ["not_allowed"] * 3)

    async def test_concurrent_read_completion_order_differs_from_reply_order(self):
        second_started = asyncio.Event()

        async def read(args):
            if args.value == 1:
                await second_started.wait()
            else:
                second_started.set()
            return Output("返回", {"value": args.value})

        self.read.side_effect = read
        result = await self.run_case(batch(call("a"), call("b", '{"value":2}')), FINAL,
                                     max_parallel=2, tool_timeout=1)
        self.assertEqual([e.data["call_id"] for e in self.events if e.kind == "tool.succeeded"],
                         ["b", "a"])
        self.assertEqual([e.data["tool_index"] for e in self.events if e.kind == "tool.succeeded"],
                         [2, 1])
        self.assertEqual([e["call_id"] for e in result.evidence], ["a", "b"])
        replies = self.model.chat.await_args.args[0][-2:]
        self.assertEqual([r["tool_call_id"] for r in replies], ["a", "b"])
        self.assertEqual([json.loads(r["content"])["data"]["value"] for r in replies], [1, 2])

    async def test_concurrency_limit(self):
        active = peak = 0

        async def read(args):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return Output("返回", {})

        self.read.side_effect = read
        await self.run_case(batch(*(call(str(i), json.dumps({"value": i})) for i in range(5))),
                            FINAL, max_parallel=2)
        self.assertEqual(peak, 2)

    async def test_budget_reservation_happens_before_side_effects(self):
        result = await self.run_case(batch(call("a"), call("b")), max_calls=1)
        self.assertEqual((result.reason, result.calls), ("call_limit", 0))
        self.read.assert_not_awaited()

    async def test_turn_budget_retains_completed_evidence(self):
        result = await self.run_case(batch(call("a")), max_turns=1)
        self.assertEqual((result.status, result.reason), ("stopped", "turn_limit"))
        self.assertEqual(len(result.evidence), 1)
        self.model.chat.assert_awaited_once()

    async def test_repeated_batch_ignores_changed_ids_and_spacing(self):
        result = await self.run_case(batch(call("first")), batch(call("retry", '{ "value" : 1 }')))
        self.assertEqual(result.reason, "repeated_batch")
        self.read.assert_awaited_once()

    async def test_mixed_timeout_retries_only_the_failed_call(self):
        counts = {1: 0, 2: 0}

        async def read(args):
            counts[args.value] += 1
            if args.value == 2 and counts[2] == 1:
                raise TimeoutError
            return Output("成功", {"result": args.value})

        self.read.side_effect = read
        result = await self.run_case(batch(call("a"), call("b", '{"value":2}')),
                                     batch(call("c", '{"value":2}'), call("d")), FINAL)
        self.assertEqual((result.status, result.calls), ("completed", 4))
        self.assertEqual(counts, {1: 1, 2: 2})
        self.assertEqual([e["call_id"] for e in result.evidence], ["a", "c"])
        returned = self.model.chat.await_args.args[0][-2:]
        self.assertEqual([r["tool_call_id"] for r in returned], ["c", "d"])
        self.assertEqual([json.loads(r["content"])["data"]["result"] for r in returned], [2, 1])

    async def test_retry_is_bounded_and_rounds_are_closed(self):
        self.read.side_effect = TimeoutError()
        run = await self.run_case(batch(call("a")), batch(call("b")), batch(call("c")))
        self.assertEqual((run.reason, self.read.await_count), ("repeated_batch", 2))
        self.assertEqual([e.turn for e in self.events if e.kind == "turn.started"],
                         [e.turn for e in self.events if e.kind == "turn.finished"])
        self.registry = ToolRegistry(Tool("read", "可能仍在后台运行", Params, self.read, retry_on_timeout=False))
        run = await self.run_case(batch(call("a")), batch(call("b")))
        self.assertEqual((run.reason, self.read.await_count), ("repeated_batch", 3))

    async def test_duplicate_requests_share_result_but_each_gets_a_reply(self):
        result = await self.run_case(batch(call("a"), call("b")), FINAL)
        self.assertEqual(len(result.evidence), 1)
        self.read.assert_awaited_once()
        returned = self.model.chat.await_args.args[0][-2:]
        self.assertEqual([r["tool_call_id"] for r in returned], ["a", "b"])
        self.assertEqual(returned[0]["content"], returned[1]["content"])

    async def test_malformed_or_duplicate_call_id_rejects_entire_batch(self):
        bad = [batch(call("a"), call("a")), batch(call("a"), {"id": "b"}),
               {"tool_calls": "not a list"}, {"content": "  "}]
        for message in bad:
            with self.subTest(message=message):
                result = await self.run_case(message)
                self.assertEqual(result.reason, "protocol_error")
        self.read.assert_not_awaited()

    async def test_partial_tool_failure_keeps_valid_evidence_and_redacts_error(self):
        async def read(args):
            if args.value == 1:
                raise RuntimeError("私有错误")
            return Output("成功", {"value": args.value})

        self.read.side_effect = read
        result = await self.run_case(batch(call("bad"), call("good", '{"value":2}')), FINAL)
        self.assertEqual([row["call_id"] for row in result.evidence], ["good"])
        replies = self.model.chat.await_args.args[0][-2:]
        self.assertEqual(json.loads(replies[0]["content"])["error"], "execution_error")
        self.assertNotIn("私有错误", str(replies) + str(self.events))

    async def test_large_tool_result_is_not_sent(self):
        self.read.return_value = Output("过大", {"payload": "大" * 500})
        result = await self.run_case(batch(call("a")), FINAL, max_result_chars=100)
        self.assertFalse(result.evidence)
        reply = self.model.chat.await_args.args[0][-1]
        self.assertEqual(json.loads(reply["content"])["error"], "result_limit")

    async def test_tool_timeout_returns_control_to_model(self):
        async def wait(_):
            await asyncio.Event().wait()

        self.read.side_effect = wait
        result = await self.run_case(batch(call("a")), FINAL, tool_timeout=0.02)
        self.assertEqual(result.reason, "no_evidence")
        reply = self.model.chat.await_args.args[0][-1]
        self.assertEqual(json.loads(reply["content"])["error"], "timeout")
        failure = next(e.data for e in self.events if e.kind == "tool.failed")
        self.assertGreater(failure["duration_ms"], 0)
        self.assertIn("queue_ms", failure)

    async def test_queue_time_is_distinct_from_tool_execution(self):
        async def read(args):
            if args.value == 1:
                await asyncio.sleep(0.025)
            return Output("成功", {})

        self.read.side_effect = read
        await self.run_case(batch(call("a"), call("b", '{"value":2}')), FINAL, max_parallel=1)
        first, second = [e.data for e in self.events if e.kind == "tool.succeeded"]
        self.assertGreater(first["duration_ms"], 0)
        self.assertGreater(second["queue_ms"], 0)

    async def test_model_timeout_and_transport_failure(self):
        async def wait(*args, **kwargs):
            await asyncio.Event().wait()

        self.model.chat.side_effect = wait
        agent = Agent(self.model, self.registry, "系统提示", Budget(timeout=0.25))
        result = await agent.run("测试", on_event=self.events.append)
        self.assertEqual(result.reason, "deadline")
        self.assertEqual(self.events[-3].kind, "model.cancelled")
        self.assertGreater(self.events[-3].data["duration_ms"], 0)
        self.assertEqual(self.events[-2].kind, "turn.finished")
        self.assertEqual(result.usage.missing_turns, 1)
        self.assertIsNone(result.usage.total_tokens)
        result = await self.run_case(ModelError("网络超时"))
        self.assertEqual(result.reason, "model_error")

    async def test_stream_closes_and_cancels_pending_model(self):
        started, cleaned = asyncio.Event(), asyncio.Event()

        async def wait(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        self.model.chat.side_effect = wait
        stream = Agent(self.model, self.registry, "测试").stream("问题")
        async with asyncio.timeout(2):
            self.assertEqual((await anext(stream)).kind, "run.started")
            await started.wait()
            await stream.aclose()
            self.assertTrue(cleaned.is_set())
