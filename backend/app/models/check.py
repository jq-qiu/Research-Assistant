"""用固定的合成文本验证所选服务，真实调用仅在手动运行时发生。"""

import argparse
import asyncio
import json

from .client import ModelClient, ModelError


async def check_chat(client: ModelClient) -> str:
    tool = {
        "type": "function",
        "function": {
            "name": "get_conversion_rate",
            "description": "查询指定月份的转化率。",
            "parameters": {
                "type": "object",
                "properties": {"month": {"type": "string", "description": "YYYY-MM"}},
                "required": ["month"],
            },
        },
    }
    message = await client.chat(
        [{"role": "user", "content": "请调用工具查询 2026 年 7 月的转化率。只调用一次，不要猜值。"}],
        tools=[tool],
    )
    try:
        calls = message["tool_calls"]
        fn = calls[0]["function"]
        if (len(calls) != 1 or fn["name"] != "get_conversion_rate"
                or json.loads(fn["arguments"]) != {"month": "2026-07"}):
            raise ValueError
    except (KeyError, TypeError, IndexError, ValueError):
        raise ModelError("模型未返回预期的工具名和月份") from None
    return "工具调用参数正确"


async def check_embedding(client: ModelClient) -> str:
    vectors = await client.embed(["电商转化率"])
    return f"向量维度 {len(vectors[0])}"


async def check_rerank(client: ModelClient) -> str:
    results = await client.rerank("转化率的分母", ["物流时长", "转化率等于转化次数除以访问量"], top_n=1)
    if results[0]["index"] != 1:
        raise ModelError("排名第一的文档不符合预期")
    return "相关文档排名第一"


async def main() -> int:
    checks = {"chat": check_chat, "embedding": check_embedding, "rerank": check_rerank}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=[*checks, "all"])
    target = parser.parse_args().service
    failed = False
    async with ModelClient() as client:
        for name, check in checks.items():
            if target not in (name, "all"):
                continue
            try:
                result = await check(client)
                print(f"{name} 通过，{result}")
            except ModelError as exc:
                failed = True
                print(f"{name} 失败，{exc}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
