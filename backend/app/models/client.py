"""调用本机 WorkBuddy 对话服务与硅基流动检索服务。"""

import asyncio
import math
import os
from pathlib import Path

import httpx
from dotenv import dotenv_values

from .usage import TokenUsage, UsageSink


ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DEFAULT_CHAT_BASE = "http://127.0.0.1:8790/v1"
# 只有临时性失败值得重试；400/401 之类重试也不会改变结果。
_RETRY_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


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

    async def _post(self, endpoint: str, body: dict) -> dict:
        # 两个服务只接收各自的凭据，禁止配置错误将令牌发往其他地址。
        if endpoint == "chat/completions":
            base = self._get("LLM_BASE_URL").rstrip("/")
            allowed = self._allowed_chat_bases()
            if base not in allowed:
                raise ModelError(f"对话服务地址不在允许列表：{base}")
            key = self._bridge_token()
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
        # 默认只允许本机桥接；容器或其它兼容端点用逗号分隔显式加入白名单。
        # 白名单只接受 http(s) 绝对地址，防止配置错误把桥接令牌发往其它协议。
        extra = self._env.get("LLM_ALLOWED_BASES") or os.environ.get("LLM_ALLOWED_BASES")
        allowed = {DEFAULT_CHAT_BASE}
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

    async def chat(
        self, messages: list[dict], *, tools: list[dict] | None = None,
        max_tokens: int | None = None, on_usage: UsageSink | None = None, json_output: bool = False,
        model: str | None = None,
    ) -> dict:
        body = {"model": model or self.chat_model, "messages": messages, "stream": False}
        if tools:
            body["tools"] = tools
        if json_output:
            body["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        payload = await self._post("chat/completions", body)
        # 被截断的回答同样可能消耗额度，先记录服务用量再校验正文。
        usage = TokenUsage.parse(payload.get("usage"))
        if on_usage is not None and usage is not None:
            on_usage(usage)
        try:
            choice = payload["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError):
            raise ModelError("对话响应缺少消息") from None
        if choice.get("finish_reason") in {"length", "content_filter"}:
            raise ModelError("模型响应被截断或拦截，已停止执行")
        if not isinstance(message, dict) or not (message.get("content") or message.get("tool_calls")):
            raise ModelError("对话响应没有正文或工具调用")
        return message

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
    ) -> dict:
        override = self._client.review_model() if self._stage == "verifier" else None
        if override is None:
            return await self._client.chat(
                messages, tools=tools, max_tokens=max_tokens, on_usage=on_usage, json_output=json_output,
            )
        return await self._client.chat(
            messages, tools=tools, max_tokens=max_tokens, on_usage=on_usage,
            json_output=json_output, model=override,
        )
