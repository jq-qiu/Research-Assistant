"""离线校验模型请求的路由、密钥隔离与返回值检查。"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app.models.client import ModelClient, ModelError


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
