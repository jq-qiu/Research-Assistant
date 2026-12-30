"""调用 DeepSeek 官方对话服务（或本机桥接）与硅基流动检索服务。"""

import asyncio
import json
import math
import os
from pathlib import Path
from typing import Callable

import httpx
from dotenv import dotenv_values

from .usage import TokenUsage, UsageSink


ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DEFAULT_CHAT_BASE = "http://127.0.0.1:8790/v1"
# 官方 DeepSeek 只接受自己的密钥，本机桥接只接受令牌文件，二者按地址隔离。
DEEPSEEK_CHAT_BASES = frozenset({"https://api.deepseek.com", "https://api.deepseek.com/v1"})
# 只有临时性失败值得重试；400/401 之类重试也不会改变结果。
_RETRY_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
# 流式返回时的增量回调：(channel, text)，channel 为 reasoning / content / tool。
type DeltaSink = Callable[[str, str], None]


class ModelError(RuntimeError):
    """只携带操作与状态，不暴露密钥、请求内容或响应正文。"""


class ModelClient:
    def __init__(self, env_file: Path = ENV_FILE, *, transport: httpx.AsyncBaseTransport | None = None,
                 retries: int = 2, backoff: float = 1.0):
        if retries < 0:
            raise ValueError("重试次数不能为负")
        self._env = dotenv_values(env_file, encoding="utf-8-sig", interpolate=False)
        self._retries = retries
        self._backoff = backoff
        self._http = httpx.AsyncClient(
            transport=transport, timeout=httpx.Timeout(90, connect=10),
            trust_env=False, follow_redirects=False,
        )

    async def __aenter__(self):
        await self._http.__aenter__()
        return self

    async def __aexit__(self, *args):
        await self._http.__aexit__(*args)

    def _get(self, name: str) -> str:
        value = os.environ.get(name, self._env.get(name))
        if not value or not value.strip():
            raise ModelError(f"缺少配置项 {name}")
        return value.strip()

    @property
    def chat_model(self) -> str:
        return self._get("LLM_MODEL")

    def review_model(self) -> str | None:
        """审查阶段可选的独立模型：配置 LLM_REVIEW_MODEL 时生效，未配置返回 None。"""
        value = os.environ.get("LLM_REVIEW_MODEL") or self._env.get("LLM_REVIEW_MODEL")
        return value.strip() if value and value.strip() else None

    def model_for(self, stage: str) -> str:
        """审查阶段可用独立模型：配置 LLM_REVIEW_MODEL 时生效，否则沿用 LLM_MODEL。"""
        override = self.review_model() if stage == "verifier" else None
        return override or self.chat_model

    def for_stage(self, stage: str) -> "StageModel":
        return StageModel(self, stage)

    def _bridge_token(self) -> str:
        try:
            token = Path(self._get("LLM_API_KEY_FILE")).expanduser().read_text(
                encoding="utf-8-sig"
            ).strip()
        except (OSError, UnicodeError):
            raise ModelError("无法读取本地桥接令牌，请检查桥接是否启动") from None
        if not token:
            raise ModelError("本地桥接令牌为空")
        return token

    def _chat_route(self) -> tuple[str, str]:
        """按地址选择对话服务与凭据：官方地址用 LLM_API_KEY，其余允许地址用桥接令牌文件。"""
        base = self._get("LLM_BASE_URL").rstrip("/")
        if base in DEEPSEEK_CHAT_BASES:
            return base, self._get("LLM_API_KEY")
        if base not in self._allowed_chat_bases():
            raise ModelError(f"对话服务地址不在允许列表：{base}")
        return base, self._bridge_token()

    async def _post(self, endpoint: str, body: dict) -> dict:
        # 两个服务只接收各自的凭据，禁止配置错误将令牌发往其他地址。
        if endpoint == "chat/completions":
            base, key = self._chat_route()
        else:
            base = self._get("SILICONFLOW_BASE_URL").rstrip("/")
            if base != "https://api.siliconflow.cn/v1":
                raise ModelError("检索服务地址与硅基流动不匹配")
            key = self._get("SILICONFLOW_API_KEY")
        response = await self._send(endpoint, base, key, body)
        try:
            payload = response.json()
        except ValueError:
            raise ModelError(f"{endpoint} 配置或返回格式无效") from None
        if not isinstance(payload, dict):
            raise ModelError(f"{endpoint} 未返回对象")
        return payload

    def _allowed_chat_bases(self) -> set[str]:
        # 默认允许本机桥接与官方 DeepSeek；容器或其它兼容端点用逗号分隔显式加入白名单。
        # 白名单只接受 http(s) 绝对地址，防止配置错误把桥接令牌发往其它协议。
        extra = self._env.get("LLM_ALLOWED_BASES") or os.environ.get("LLM_ALLOWED_BASES")
        allowed = {DEFAULT_CHAT_BASE, *DEEPSEEK_CHAT_BASES}
        for item in (extra or "").split(","):
            base = item.strip().rstrip("/")
            if base and base.startswith(("http://", "https://")):
                allowed.add(base)
        return allowed

    async def _send(self, endpoint: str, base: str, key: str, body: dict) -> httpx.Response:
        attempt = 0
        while True:
            try:
                response = await self._http.post(
                    f"{base}/{endpoint}", json=body, headers={"Authorization": f"Bearer {key}"}
                )
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status not in _RETRY_STATUS or attempt >= self._retries:
                    raise ModelError(f"{endpoint} 返回 HTTP {status}") from None
                await self._wait(attempt, exc.response.headers.get("Retry-After"))
                attempt += 1
            except httpx.TransportError:
                # 连接失败、超时和连接重置都属临时故障；超时不区分读写方向。
                if attempt >= self._retries:
                    raise ModelError(f"{endpoint} 连接失败或超时") from None
                await self._wait(attempt, None)
                attempt += 1
            except httpx.RequestError:
                # RequestError 中不属于 TransportError 的成员（DecodingError、
                # TooManyRedirects 等）不重试，但必须归一成 ModelError，不能原样抛给运行时。
                raise ModelError(f"{endpoint} 请求失败或响应无法解码") from None
            except ValueError:
                raise ModelError(f"{endpoint} 配置或返回格式无效") from None

    async def _wait(self, attempt: int, retry_after: str | None) -> None:
        delay = self._backoff * (2 ** attempt)
        if retry_after:
            try:
                delay = max(delay, float(retry_after))
            except ValueError:
                pass
        await asyncio.sleep(min(delay, 20.0))

    @staticmethod
    def _report_usage(on_usage: UsageSink | None, usage: TokenUsage | None) -> None:
        if on_usage is not None and usage is not None:
            on_usage(usage)

    @staticmethod
    def _accept(finish_reason: object, message: object) -> dict:
        # 被截断的回答同样可能消耗额度，调用方已先记录服务用量再校验正文。
        if finish_reason in {"length", "content_filter"}:
            raise ModelError("模型响应被截断或拦截，已停止执行")
        if not isinstance(message, dict) or not (message.get("content") or message.get("tool_calls")):
            raise ModelError("对话响应没有正文或工具调用")
        return message

    @staticmethod
    def _message_from(payload: object) -> tuple[object, object]:
        try:
            choice = payload["choices"][0]
            return choice.get("finish_reason"), choice["message"]
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ModelError("对话响应缺少消息") from None

    async def chat(
        self, messages: list[dict], *, tools: list[dict] | None = None,
        max_tokens: int | None = None, on_usage: UsageSink | None = None, json_output: bool = False,
        model: str | None = None, on_delta: DeltaSink | None = None,
    ) -> dict:
        body = {"model": model or self.chat_model, "messages": messages, "stream": on_delta is not None}
        if on_delta is not None:
            # 流式请求让服务端在结尾补一条用量；忽略该字段的兼容端点也不影响正文。
            body["stream_options"] = {"include_usage": True}
        if tools:
            body["tools"] = tools
        if json_output:
            body["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if on_delta is None:
            payload = await self._post("chat/completions", body)
            self._report_usage(on_usage, TokenUsage.parse(payload.get("usage")))
            finish_reason, message = self._message_from(payload)
            return self._accept(finish_reason, message)
        stream = ChatStream(on_delta)
        payload = await self._post_stream("chat/completions", body, stream)
        if payload is not None:
            # 兼容端点忽略 stream 直接返回整段 JSON 时，按普通响应处理。
            self._report_usage(on_usage, TokenUsage.parse(payload.get("usage")))
            finish_reason, message = self._message_from(payload)
            return self._accept(finish_reason, message)
        self._report_usage(on_usage, stream.usage)
        return self._accept(stream.finish_reason, stream.message())

    async def _post_stream(self, endpoint: str, body: dict, stream: "ChatStream") -> dict | None:
        """发起流式请求；服务端返回整段 JSON 时把 payload 原样带回。"""
        base, key = self._chat_route()
        attempt = 0
        while True:
            try:
                async with self._http.stream(
                    "POST", f"{base}/{endpoint}", json=body, headers={"Authorization": f"Bearer {key}"}
                ) as response:
                    response.raise_for_status()
                    if "text/event-stream" not in response.headers.get("content-type", ""):
                        raw = await response.aread()
                        try:
                            payload = json.loads(raw)
                        except ValueError:
                            raise ModelError(f"{endpoint} 配置或返回格式无效") from None
                        if not isinstance(payload, dict):
                            raise ModelError(f"{endpoint} 未返回对象")
                        return payload
                    async for line in response.aiter_lines():
                        stream.feed_line(line)
                    return None
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                # 已经展示过增量的回答不再重试，避免前端出现重复文本。
                if stream.started or status not in _RETRY_STATUS or attempt >= self._retries:
                    raise ModelError(f"{endpoint} 返回 HTTP {status}") from None
                await self._wait(attempt, exc.response.headers.get("Retry-After"))
                attempt += 1
            except httpx.TransportError:
                if stream.started or attempt >= self._retries:
                    raise ModelError(f"{endpoint} 连接失败或超时") from None
                await self._wait(attempt, None)
                attempt += 1
            except httpx.RequestError:
                raise ModelError(f"{endpoint} 请求失败或响应无法解码") from None
            except ValueError:
                raise ModelError(f"{endpoint} 配置或返回格式无效") from None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        payload = await self._post("embeddings", {
            "model": self._get("EMBEDDING_MODEL"), "input": texts, "encoding_format": "float",
        })
        try:
            items = sorted(payload["data"], key=lambda row: row["index"])
            if [row["index"] for row in items] != list(range(len(texts))):
                raise ValueError
            vectors = [row["embedding"] for row in items]
            if not vectors[0] or any(
                not isinstance(v, list) or len(v) != len(vectors[0])
                or not all(math.isfinite(x) for x in v) for v in vectors
            ):
                raise ValueError
        except (KeyError, IndexError, TypeError, ValueError):
            raise ModelError("向量数量、索引或维度无效") from None
        return vectors

    async def rerank(self, query: str, documents: list[str], *, top_n: int) -> list[dict]:
        if not 1 <= top_n <= len(documents):
            raise ValueError("top_n 应在 1 与文档数量之间")
        payload = await self._post("rerank", {
            "model": self._get("RERANK_MODEL"), "query": query,
            "documents": documents, "top_n": top_n, "return_documents": False,
        })
        try:
            results = payload["results"]
            indexes = [row["index"] for row in results]
            if (len(indexes) != top_n or len(set(indexes)) != top_n
                    or any(type(i) is not int or not 0 <= i < len(documents) for i in indexes)
                    or not all(math.isfinite(row["relevance_score"]) for row in results)):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ModelError("重排数量、文档索引或分数无效") from None
        return results


class ChatStream:
    """把 OpenAI 兼容的流式分片拼回一条完整消息，同时把文本增量交给回调。

    增量分三类：reasoning（思考过程）、content（正文）、tool（工具参数 JSON 片段）。
    思考内容只用于实时展示，不进入下一轮消息，避免把推理文本当成对话历史回传。
    """

    def __init__(self, on_delta: DeltaSink):
        self._on_delta = on_delta
        self._content: list[str] = []
        self._calls: dict[int, dict] = {}
        self.finish_reason: str | None = None
        self.usage: TokenUsage | None = None
        # 一旦向界面送出过增量，重试就会导致文本重复。
        self.started = False

    def feed_line(self, line: str) -> None:
        line = line.strip()
        if not line or line.startswith(":") or not line.startswith("data:"):
            return
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            chunk = json.loads(data)
        except ValueError:
            raise ModelError("chat/completions 配置或返回格式无效") from None
        if not isinstance(chunk, dict):
            raise ModelError("chat/completions 未返回对象")
        if (usage := TokenUsage.parse(chunk.get("usage"))) is not None:
            self.usage = usage
        choices = chunk.get("choices") or []
        if not choices:
            return
        if not isinstance(choices[0], dict):
            raise ModelError("chat/completions 返回格式无效")
        choice = choices[0]
        if choice.get("finish_reason"):
            self.finish_reason = choice["finish_reason"]
        delta = choice.get("delta") or {}
        if not isinstance(delta, dict):
            raise ModelError("chat/completions 返回格式无效")
        if isinstance(delta.get("reasoning_content"), str) and delta["reasoning_content"]:
            self._emit("reasoning", delta["reasoning_content"])
        if isinstance(delta.get("content"), str) and delta["content"]:
            self._content.append(delta["content"])
            self._emit("content", delta["content"])
        for item in delta.get("tool_calls") or []:
            self._merge_tool_call(item)

    def _emit(self, channel: str, text: str) -> None:
        self.started = True
        self._on_delta(channel, text)

    def _merge_tool_call(self, item: object) -> None:
        if not isinstance(item, dict):
            raise ModelError("chat/completions 工具调用格式无效")
        index = item.get("index", 0)
        if type(index) is not int or index < 0:
            raise ModelError("chat/completions 工具调用格式无效")
        call = self._calls.setdefault(
            index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
        )
        if isinstance(item.get("id"), str) and item["id"]:
            call["id"] = item["id"]
        if isinstance(item.get("type"), str) and item["type"]:
            call["type"] = item["type"]
        function = item.get("function") or {}
        if not isinstance(function, dict):
            raise ModelError("chat/completions 工具调用格式无效")
        if isinstance(function.get("name"), str) and function["name"]:
            call["function"]["name"] += function["name"]
        if isinstance(function.get("arguments"), str) and function["arguments"]:
            call["function"]["arguments"] += function["arguments"]
            self._emit("tool", function["arguments"])

    def message(self) -> dict:
        message: dict = {"role": "assistant"}
        if self._content:
            message["content"] = "".join(self._content)
        if self._calls:
            message["tool_calls"] = [self._calls[i] for i in sorted(self._calls)]
        return message


class StageModel:
    """按阶段绑定的轻量视图，接口与 ModelClient.chat 一致，供 request_turn 直接调用。

    只在审查阶段且配置了 LLM_REVIEW_MODEL 时才传 model，其余情况与直接用 client 完全一致。
    """

    def __init__(self, client: ModelClient, stage: str):
        self._client = client
        self._stage = stage

    async def chat(
        self, messages: list[dict], *, tools: list[dict] | None = None,
        max_tokens: int | None = None, on_usage: UsageSink | None = None, json_output: bool = False,
        on_delta: DeltaSink | None = None,
    ) -> dict:
        override = self._client.review_model() if self._stage == "verifier" else None
        options = {"tools": tools, "max_tokens": max_tokens, "on_usage": on_usage,
                   "json_output": json_output, "on_delta": on_delta}
        if override is None:
            return await self._client.chat(messages, **options)
        return await self._client.chat(messages, model=override, **options)
