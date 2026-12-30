"""离线校验模型请求的路由、密钥隔离与返回值检查。"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app.models.client import ModelClient, ModelError
from app.models.usage import RunUsage, TokenUsage
from tests.goals import goal
from app.runtime.agent import Agent
from app.tools.analysis import Dataset
from app.tools.data_tools import data_registry


def sse_response(events, *, done=True):
    """把一组 OpenAI 兼容分片编码成 SSE 响应。"""
    lines = [f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events]
    if done:
        lines.append("data: [DONE]\n\n")
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content="".join(lines).encode())


class ModelClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.token = root / "token"
        self.token.write_text("test-local", encoding="utf-8")
        self.env = root / ".env"
        self.env.write_text(
            "LLM_BASE_URL=http://127.0.0.1:8790/v1\nLLM_MODEL=test-chat\n"
            f"LLM_API_KEY_FILE={self.token.as_posix()}\n"
            "SILICONFLOW_BASE_URL=https://api.siliconflow.cn/v1\n"
            "SILICONFLOW_API_KEY=test-search\nEMBEDDING_MODEL=test-vector\n"
            "RERANK_MODEL=test-rerank\n",
            encoding="utf-8",
        )
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def client(self, handler):
        return ModelClient(self.env, transport=httpx.MockTransport(handler))

    async def test_review_stage_can_route_to_its_own_model(self):
        seen = []

        def respond(request):
            seen.append(json.loads(request.content)["model"])
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        async with self.client(respond) as client:
            self.assertEqual(client.model_for("verifier"), "test-chat")
            await client.for_stage("verifier").chat([{"role": "user", "content": "审"}])
            await client.for_stage("agent").chat([{"role": "user", "content": "查"}])
            with patch.dict(os.environ, {"LLM_REVIEW_MODEL": "review-model"}):
                await client.for_stage("verifier").chat([{"role": "user", "content": "审"}])
                await client.for_stage("planner").chat([{"role": "user", "content": "规划"}])
        self.assertEqual(seen, ["test-chat", "test-chat", "review-model", "test-chat"])

    async def test_official_deepseek_uses_api_key_and_bridge_uses_token_file(self):
        seen = []

        def respond(request):
            seen.append((request.url.host, request.url.path, request.headers["authorization"]))
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        async with self.client(respond) as client:
            await client.chat([])
        base = "LLM_BASE_URL=http://127.0.0.1:8790/v1"
        self.env.write_text(self.env.read_text(encoding="utf-8").replace(
            base, "LLM_BASE_URL=https://api.deepseek.com/v1") + "LLM_API_KEY=official-key\n", encoding="utf-8")
        async with self.client(respond) as client:
            await client.chat([])
        self.assertEqual(seen, [
            ("127.0.0.1", "/v1/chat/completions", "Bearer test-local"),
            ("api.deepseek.com", "/v1/chat/completions", "Bearer official-key"),
        ])
        # 官方地址缺少 LLM_API_KEY 时直接报错，不回退到桥接令牌文件。
        self.env.write_text(self.env.read_text(encoding="utf-8").replace(
            "LLM_API_KEY=official-key\n", ""), encoding="utf-8")
        async with self.client(lambda _: self.fail("缺少密钥不应发送请求")) as client:
            with self.assertRaisesRegex(ModelError, "LLM_API_KEY"):
                await client.chat([])

    async def test_streaming_assembles_content_usage_and_channels(self):
        chunks = [
            {"choices": [{"delta": {"role": "assistant", "reasoning_content": ""}}]},
            {"choices": [{"delta": {"reasoning_content": "先算"}}]},
            {"choices": [{"delta": {"content": '{"ok":'}}]},
            {"choices": [{"delta": {"content": "true}"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10}},
        ]
        bodies, deltas, usages = [], [], []

        def respond(request):
            bodies.append(json.loads(request.content))
            return sse_response(chunks)

        async with self.client(respond) as client:
            message = await client.chat(
                [{"role": "user", "content": "查"}], max_tokens=64,
                on_delta=lambda channel, text: deltas.append((channel, text)),
                on_usage=usages.append,
            )
        self.assertTrue(bodies[0]["stream"])
        self.assertEqual(bodies[0]["stream_options"], {"include_usage": True})
        self.assertEqual(bodies[0]["max_tokens"], 64)
        self.assertEqual(message, {"role": "assistant", "content": '{"ok":true}'})
        self.assertEqual(deltas, [("reasoning", "先算"), ("content", '{"ok":'), ("content", "true}")])
        self.assertEqual(usages, [TokenUsage(6, 4, 10)])

    async def test_streaming_merges_tool_call_fragments(self):
        chunks = [
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                                     "function": {"name": "ratio", "arguments": ""}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '{"month":'}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"2026-07"}'}}]}}]},
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        ]
        deltas = []
        async with self.client(lambda _: sse_response(chunks)) as client:
            message = await client.chat([], on_delta=lambda channel, text: deltas.append((channel, text)))
        self.assertEqual(message["tool_calls"], [{
            "id": "call_1", "type": "function",
            "function": {"name": "ratio", "arguments": '{"month":"2026-07"}'},
        }])
        self.assertEqual(deltas, [("tool", '{"month":'), ("tool", '"2026-07"}')])

    async def test_stream_retries_before_first_delta_but_not_after(self):
        calls = []

        def flaky(request):
            calls.append(1)
            if len(calls) == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return sse_response([
                {"choices": [{"delta": {"content": "恢复"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ])

        async with self.client(flaky) as client:
            text = []
            message = await client.chat([], on_delta=lambda channel, value: text.append((channel, value)))
        self.assertEqual(message["content"], "恢复")
        self.assertEqual(text, [("content", "恢复")])
        self.assertEqual(len(calls), 2)

        class Broken(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield 'data: {"choices":[{"delta":{"content":"半"}}]}\n\n'.encode()
                raise httpx.ReadError("断开")

        broken = []

        def midstream(request):
            broken.append(1)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Broken())

        seen = []
        async with self.client(midstream) as client:
            with self.assertRaises(ModelError):
                await client.chat([], on_delta=lambda channel, value: seen.append(value))
        self.assertEqual(seen, ["半"])
        self.assertEqual(len(broken), 1)  # 已展示增量后不再重试，避免文本重复

    async def test_streamed_truncation_reports_usage_then_fails(self):
        chunks = [
            {"choices": [{"delta": {"content": "截断"}}]},
            {"choices": [{"delta": {}, "finish_reason": "length"}],
             "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}},
        ]
        usages = []
        async with self.client(lambda _: sse_response(chunks)) as client:
            with self.assertRaisesRegex(ModelError, "截断"):
                await client.chat([], on_delta=lambda channel, text: None, on_usage=usages.append)
        self.assertEqual(usages, [TokenUsage(3, 2, 5)])

    async def test_runtime_emits_coalesced_model_deltas(self):
        def respond(request):
            body = json.loads(request.content)
            if "response_format" in body:
                text = goal()["content"]
                return sse_response([
                    {"choices": [{"delta": {"content": text[:8]}}]},
                    {"choices": [{"delta": {"content": text[8:]}}]},
                    {"choices": [{"delta": {}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}},
                ])
            if body["messages"][-1]["role"] == "tool":
                return sse_response([
                    {"choices": [{"delta": {"reasoning_content": "先想"}}]},
                    {"choices": [{"delta": {"content": "20%"}}]},
                    {"choices": [{"delta": {}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 30, "completion_tokens": 2, "total_tokens": 32}},
                ])
            return sse_response([
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "q", "type": "function",
                                                         "function": {"name": "calculate_conversion_rate",
                                                                      "arguments": "{}"}}]}}]},
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}],
                 "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}},
            ])

        events = []
        table = Dataset("样本", (("2026-07", "访客", 5, 1),), ())
        async with self.client(respond) as client:
            agent = Agent(client, data_registry(table, semantic_review=False), "系统")
            run = await agent.run("七月", on_event=events.append)
        self.assertEqual(run.status, "completed")
        self.assertIn("20%", run.answer)
        self.assertEqual(run.usage, RunUsage(3, 0, 48, 6, 54))
        deltas = [event for event in events if event.kind == "model.delta"]
        self.assertTrue(deltas)
        self.assertEqual("".join(e.data["text"] for e in deltas
                                 if e.data["stage"] == "agent" and e.data["channel"] == "content"), "20%")
        self.assertEqual("".join(e.data["text"] for e in deltas
                                 if e.data["stage"] == "agent" and e.data["channel"] == "reasoning"), "先想")
        # 增量事件严格早于同一轮同阶段的成功事件，且序号单调递增。
        self.assertEqual([e.seq for e in events], sorted(e.seq for e in events))
        succeeded = {(e.turn, e.data["stage"]): e.seq for e in events if e.kind == "model.succeeded"}
        self.assertTrue(all(e.seq < succeeded[(e.turn, e.data["stage"])] for e in deltas))

    def test_bad_usage_is_unknown_and_zero_is_valid(self):
        self.assertEqual(TokenUsage.parse({"prompt_tokens": 12, "completion_tokens": 0}),
                         TokenUsage(12, 0, 12))
        for bad in (None, [], {}, {"prompt_tokens": 1}, {"prompt_tokens": 0, "completion_tokens": False},
                    {"prompt_tokens": "7", "completion_tokens": 1},
                    {"prompt_tokens": 4, "completion_tokens": -1},
                    {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 2}):
            self.assertIsNone(TokenUsage.parse(bad))

    async def test_per_turn_usage_never_enters_messages_or_another_run(self):
        def respond(request):
            body = json.loads(request.content)
            self.assertNotIn("prompt_tokens", request.content.decode())
            if "response_format" in body:
                return httpx.Response(200, json={"choices": [{"message": goal()}],
                                                 "usage": {"prompt_tokens": 8, "completion_tokens": 2}})
            final = body["messages"][-1]["role"] == "tool"
            message = {"content": "20%"} if final else {"tool_calls": [{
                "type": "function", "id": "q",
                "function": {"name": "calculate_conversion_rate", "arguments": "{}"},
            }]}
            reply = {"choices": [{"message": message}]}
            if not final or body["messages"][1]["content"] == "完整":
                reply["usage"] = {"prompt_tokens": 30 if final else 10, "completion_tokens": 2,
                                  "completion_tokens_details": {"reasoning_tokens": 1}}
            return httpx.Response(200, json=reply)

        events = []
        table = Dataset("样本", (("2026-07", "访客", 5, 1),), ())
        async with self.client(respond) as client:
            agent = Agent(client, data_registry(table, semantic_review=False), "系统")
            full = await agent.run("完整", on_event=events.append)
            partial = await agent.run("缺一轮")
        self.assertEqual(full.status, "completed")
        self.assertEqual(full.usage, RunUsage(3, 0, 48, 6, 54))
        self.assertEqual(partial.usage, RunUsage(2, 1, 18, 4, 22))
        self.assertEqual([(e.turn, e.data["total_tokens"]) for e in events if e.kind == "model.usage"],
                         [(1, 10), (2, 12), (3, 32)])
        self.assertEqual(events[-1].data["usage"]["total_tokens"], 54)

    async def test_truncated_reply_still_reports_usage(self):
        payload = {"usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
                   "choices": [{"finish_reason": "length", "message": {"content": "截断"}}]}
        async with self.client(lambda _: httpx.Response(200, json=payload)) as client:
            run = await Agent(client, data_registry(Dataset("样本", (), ())), "系统").run("分析")
        self.assertEqual(run.reason, "model_error")
        self.assertEqual(run.usage, RunUsage(1, 0, 10, 4, 14))

    async def test_review_usage_counted_once_and_separated_by_stage(self):
        def respond(request):
            body = json.loads(request.content)
            if "response_format" in body:
                self.assertEqual(body["response_format"], {"type": "json_object"})
                self.assertNotIn("tools", body)
                message = ({"content": '{"decision":"approve","evidence_ids":[1]}'}
                           if "report" in json.loads(body["messages"][-1]["content"]) else goal())
                usage = {"prompt_tokens": 100, "completion_tokens": 12, "total_tokens": 112}
            else:
                self.assertIn("tools", body)
                message = {"content": "完成"} if body["messages"][-1]["role"] == "tool" else {
                    "tool_calls": [{"id": "q", "type": "function",
                                    "function": {"name": "calculate_conversion_rate", "arguments": "{}"}}]}
                usage = {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50,
                         "prompt_cache_hit_tokens": 15, "prompt_cache_miss_tokens": 25}
            return httpx.Response(200, json={"usage": usage, "choices": [{"message": message}]})

        events = []
        table = Dataset("样本", (("2026-07", "访客", 5, 1),), ())
        async with self.client(respond) as client:
            run = await Agent(client, data_registry(table), "系统").run("七月", on_event=events.append)
        self.assertEqual(run.status, "completed")
        self.assertEqual(run.usage, RunUsage(4, 0, 280, 44, 324))
        self.assertEqual([(e.data["stage"], e.data["total_tokens"]) for e in events if e.kind == "model.usage"],
                         [("planner", 112), ("agent", 50), ("agent", 50), ("verifier", 112)])

    async def test_separate_keys_tools_and_token_rotation(self):
        def respond(request):
            body = json.loads(request.content)
            if request.url.path == "/v1/chat/completions":
                self.assertEqual(request.url.host, "127.0.0.1")
                self.assertEqual(request.headers["authorization"], "Bearer " + self.token.read_text())
                self.assertEqual(body["model"], "test-chat")
                self.assertEqual(body["tools"][0]["function"]["name"], "ratio")
                return httpx.Response(200, json={"choices": [{"message": {"content": "已收到"}}]})
            self.assertEqual(request.url.host, "api.siliconflow.cn")
            self.assertEqual(request.headers["authorization"], "Bearer test-search")
            if request.url.path == "/v1/embeddings":
                self.assertEqual(body["model"], "test-vector")
                return httpx.Response(200, json={"data": [
                    {"index": 1, "embedding": [0.2]}, {"index": 0, "embedding": [0.1]},
                ]})
            self.assertEqual(request.url.path, "/v1/rerank")
            self.assertEqual(body["model"], "test-rerank")
            return httpx.Response(200, json={"results": [{"index": 1, "relevance_score": 0.9}]})

        async with self.client(respond) as client:
            tools = [{"type": "function", "function": {"name": "ratio"}}]
            for key in ("test-local", "test-rotated"):
                self.token.write_text(key, encoding="utf-8")
                msg = await client.chat([{"role": "user", "content": "分析"}], tools=tools)
                self.assertEqual(msg["content"], "已收到")
            self.assertEqual(await client.embed(["甲", "乙"]), [[0.1], [0.2]])
            ranked = await client.rerank("乙", ["甲", "乙"], top_n=1)
            self.assertEqual(ranked[0]["index"], 1)

    async def test_chat_does_not_require_retrieval_key(self):
        self.env.write_text(self.env.read_text(encoding="utf-8").split("SILICONFLOW_")[0], encoding="utf-8")
        reply = {"choices": [{"message": {"content": "可用"}}]}
        async with self.client(lambda _: httpx.Response(200, json=reply)) as client:
            self.assertEqual((await client.chat([]))["content"], "可用")
            with self.assertRaisesRegex(ModelError, "缺少配置项"):
                await client.embed(["甲"])

    async def test_wrong_recipient_blocked_before_request(self):
        os.environ["LLM_BASE_URL"] = "https://api.siliconflow.cn/v1"
        os.environ["SILICONFLOW_BASE_URL"] = "http://127.0.0.1:8790/v1"
        async with self.client(lambda _: self.fail("不应发送请求")) as client:
            with self.assertRaises(ModelError):
                await client.chat([])
            with self.assertRaises(ModelError):
                await client.embed(["甲"])

    async def test_reject_invalid_results(self):
        reply = {"data": [{"index": 0, "embedding": [0.1]}],
                 "results": [{"index": 9, "relevance_score": 0.7}]}
        async with self.client(lambda _: httpx.Response(200, json=reply)) as client:
            with self.assertRaises(ModelError):
                await client.embed(["甲", "乙"])
            with self.assertRaises(ModelError):
                await client.rerank("乙", ["甲", "乙"], top_n=1)
            with self.assertRaises(ModelError):
                await client.chat([])

    async def test_redirects_are_not_followed_and_errors_are_redacted(self):
        def respond(request):
            self.assertEqual(request.url.host, "127.0.0.1")
            return httpx.Response(307, headers={"Location": "https://example.org/private"},
                                  text="敏感内容 test-local")

        async with self.client(respond) as client:
            with self.assertRaisesRegex(ModelError, "HTTP 307") as failure:
                await client.chat([])
        self.assertNotIn("test-local", str(failure.exception))
        self.assertNotIn("敏感内容", str(failure.exception))

    async def test_truncated_tool_response_is_rejected_before_dispatch(self):
        def respond(request):
            self.assertEqual(json.loads(request.content)["max_tokens"], 500)
            return httpx.Response(200, json={"choices": [{
                "finish_reason": "length",
                "message": {"tool_calls": [{"function": {"arguments": "{"}}]},
            }]})

        async with self.client(respond) as client:
            with self.assertRaisesRegex(ModelError, "截断"):
                await client.chat([{"role": "user", "content": "查询"}], max_tokens=500)

    async def test_non_transport_request_errors_become_model_error(self):
        # RequestError 里不属于 TransportError 的成员（DecodingError 等）不能原样抛给运行时。
        for exc in (httpx.DecodingError("bad body"), httpx.TooManyRedirects("loop")):
            with self.subTest(exc=type(exc).__name__):
                def respond(request, error=exc):
                    raise error

                async with self.client(respond) as client:
                    with self.assertRaises(ModelError) as failure:
                        await client.chat([])
                self.assertNotIsInstance(failure.exception, httpx.HTTPError)

    async def test_transient_errors_retry_then_succeed(self):
        seen = []

        def respond(request):
            seen.append(1)
            if len(seen) == 1:
                return httpx.Response(502)
            if len(seen) == 2:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "可恢复"}}]})

        async with self.client(respond) as client:
            content = await client.chat([{"role": "user", "content": "查询"}])
        self.assertEqual(content["content"], "可恢复")
        self.assertEqual(len(seen), 3)

    async def test_permanent_error_is_not_retried(self):
        seen = []

        def respond(request):
            seen.append(1)
            return httpx.Response(400)

        async with self.client(respond) as client:
            with self.assertRaisesRegex(ModelError, "HTTP 400"):
                await client.chat([])
        self.assertEqual(len(seen), 1)

    async def test_retry_stops_after_limit_and_reports_last_error(self):
        seen = []

        def respond(request):
            seen.append(1)
            return httpx.Response(503)

        async with self.client(respond) as client:
            with self.assertRaisesRegex(ModelError, "HTTP 503"):
                await client.chat([])
        self.assertEqual(len(seen), 3)  # 首次请求 + 2 次重试

    async def test_explicit_chat_base_whitelist_allows_other_endpoints(self):
        self.env.write_text(self.env.read_text(encoding="utf-8").replace(
            "http://127.0.0.1:8790/v1", "http://host.docker.internal:8791/v1"), encoding="utf-8")
        async with self.client(lambda _: self.fail("未加入白名单不应发送")) as client:
            with self.assertRaisesRegex(ModelError, "允许列表"):
                await client.chat([])
        self.env.write_text(self.env.read_text(encoding="utf-8") +
                            "LLM_ALLOWED_BASES=http://host.docker.internal:8791/v1\n", encoding="utf-8")
        async with self.client(lambda _: httpx.Response(
                200, json={"choices": [{"message": {"content": "已切换"}}]})) as client:
            self.assertEqual((await client.chat([]))["content"], "已切换")

class CostTests(unittest.TestCase):
    def test_cost_is_none_without_prices_and_computed_with_prices(self):
        # P18：未配置单价时 cost 为 None（不代表免费）；配置后按 元/千 token 计算。
        from app.models.usage import RunUsage, TokenUsage
        records = [TokenUsage(1000, 500, 1500)]
        plain = RunUsage.summarize(records, 1)
        self.assertIsNone(plain.cost)
        priced = RunUsage.summarize(records, 1, prompt_price=0.002, completion_price=0.008)
        self.assertAlmostEqual(priced.cost, 1000*0.002/1000 + 500*0.008/1000)

    def test_env_prices_flow_into_run_usage(self):
        import os
        from app.models.usage import TokenUsage
        from app.runtime.state import State
        state = State(messages=[], sink=lambda e: None, run_id="r", question="q")
        state.token_records.append(TokenUsage(2000, 1000, 3000))
        old = {k: os.environ.get(k) for k in ("LLM_PROMPT_PRICE_PER_1K", "LLM_COMPLETION_PRICE_PER_1K")}
        os.environ["LLM_PROMPT_PRICE_PER_1K"] = "0.001"
        os.environ["LLM_COMPLETION_PRICE_PER_1K"] = "0.002"
        try:
            usage = state.usage
            self.assertAlmostEqual(usage.cost, 2000*0.001/1000 + 1000*0.002/1000)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

class PruneTests(unittest.TestCase):
    def make_dir(self, *, legacy: bool = False):
        """建一个带检查点与运行库的临时目录；legacy 模拟没有 created_at 的旧库。"""
        import sqlite3
        import tempfile
        from pathlib import Path
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        folder = Path(directory.name)
        (folder / "checkpoints").mkdir()
        db = sqlite3.connect(folder / "runs.sqlite3")
        if legacy:
            db.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, dataset TEXT, question TEXT, "
                       "status TEXT, last_seq INTEGER)")
        else:
            db.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, dataset TEXT, question TEXT, "
                       "status TEXT, last_seq INTEGER, created_at REAL)")
        db.execute("CREATE TABLE events (run_id TEXT, seq INTEGER, turn INTEGER, elapsed_ms INTEGER, kind TEXT, data TEXT)")
        db.execute("CREATE TABLE conversations (run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, parent_id TEXT)")
        db.commit()
        db.close()
        return folder, (lambda: sqlite3.connect(folder / "runs.sqlite3"))

    def test_prune_respects_ttl_and_cleans_conversations(self):
        # P15：只删超过 TTL 的已完成运行，运行中的永远保留；事件与会话关联同步清理。
        import os
        import time
        from app.maintenance import prune
        folder, connect = self.make_dir()
        now = time.time()
        old = folder / "checkpoints" / "old.sqlite3"
        old.write_bytes(b"x")
        past = now - 10 * 86400
        os.utime(old, (past, past))
        (folder / "checkpoints" / "fresh.sqlite3").write_bytes(b"y")
        db = connect()
        db.execute("INSERT INTO runs VALUES ('old','d','q','completed',1,?)", (now - 10 * 86400,))
        db.execute("INSERT INTO runs VALUES ('fresh','d','q','completed',1,?)", (now - 86400,))
        db.execute("INSERT INTO runs VALUES ('live','d','q','running',1,?)", (now - 30 * 86400,))
        for run_id in ("old", "fresh", "live"):
            db.execute("INSERT INTO events VALUES (?,1,0,0,'run.started','{}')", (run_id,))
            db.execute("INSERT INTO conversations VALUES (?,?,NULL)", (run_id, f"s-{run_id}"))
        db.commit()
        db.close()
        removed = prune(folder, days=7, now=now)
        self.assertEqual(removed, {"checkpoints": 1, "runs": 1, "conversations": 1})
        self.assertFalse(old.exists())
        self.assertTrue((folder / "checkpoints" / "fresh.sqlite3").exists())
        check = connect()
        runs = {r[0] for r in check.execute("SELECT run_id FROM runs")}
        events = {r[0] for r in check.execute("SELECT DISTINCT run_id FROM events")}
        talks = {r[0] for r in check.execute("SELECT run_id FROM conversations")}
        check.close()
        self.assertEqual(runs, {"fresh", "live"})
        self.assertEqual(events, {"fresh", "live"})
        self.assertEqual(talks, {"fresh", "live"})

    def test_prune_removes_orphan_conversations(self):
        import time
        from app.maintenance import prune
        folder, connect = self.make_dir()
        now = time.time()
        db = connect()
        db.execute("INSERT INTO conversations VALUES ('ghost','s-ghost',NULL)")
        db.commit()
        db.close()
        removed = prune(folder, days=7, now=now)
        self.assertEqual(removed["conversations"], 1)

    def test_prune_legacy_runs_table_falls_back_to_file_time(self):
        # 旧库没有 created_at：按 runs.sqlite3 文件时间判定，文件早于 TTL 才清理。
        import os
        import time
        from app.maintenance import prune
        folder, connect = self.make_dir(legacy=True)
        now = time.time()
        db = connect()
        db.execute("INSERT INTO runs VALUES ('old','d','q','completed',1)")
        db.execute("INSERT INTO runs VALUES ('live','d','q','running',1)")
        db.commit()
        db.close()
        # 文件时间设为 10 天前：旧运行应被清理，running 保留。
        past = now - 10 * 86400
        os.utime(folder / "runs.sqlite3", (past, past))
        removed = prune(folder, days=7, now=now)
        self.assertEqual(removed["runs"], 1)
        check = connect()
        ids = {r[0] for r in check.execute("SELECT run_id FROM runs")}
        check.close()
        self.assertEqual(ids, {"live"})
        # 文件时间是刚刚：宁可保留，也不在缺少时间戳时误删。
        os.utime(folder / "runs.sqlite3", (now, now))
        db = connect()
        db.execute("INSERT INTO runs VALUES ('old2','d','q','completed',1)")
        db.commit()
        db.close()
        self.assertEqual(prune(folder, days=7, now=now)["runs"], 0)

class UsageCostEventTests(unittest.TestCase):
    def test_run_event_carries_cost_when_prices_configured(self):
        # 前端从 run.* 事件的 usage.cost 显示成本；asdict 不含 property，需走 as_dict。
        from app.models.usage import RunUsage, TokenUsage
        usage = RunUsage.summarize([TokenUsage(1000, 500, 1500)], 1,
                                    prompt_price=0.002, completion_price=0.004)
        data = usage.as_dict()
        self.assertAlmostEqual(data["cost"], 1000*0.002/1000 + 500*0.004/1000)
        self.assertEqual(data["prompt_tokens"], 1000)

