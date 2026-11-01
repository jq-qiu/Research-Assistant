"""在临时会话里复测同一组三轮问题，区分模型与工具耗时。会消耗对话额度。"""

import asyncio
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.memory.session import Session
from app.models.client import ModelClient
from app.olist.agent import PROMPT, olist_registry
from app.olist.catalog import load_catalog
from app.runtime.agent import Agent


QUESTIONS = (
    ("为什么 2018 年 8 月物流延迟率上升了？", [6156, 208], [6351, 393]),
    ("那7月呢？", [6096, 71], [6156, 208]),
    ("那6月呢？", [6749, 443], [6096, 71]),
)


async def run():
    catalog = load_catalog()
    inputs, elapsed, model_time = [], 0, 0
    with TemporaryDirectory() as directory:
        session = Session("月份", catalog.version, Path(directory) / "sessions.db")
        async with ModelClient() as model:
            for question, old, new in QUESTIONS:
                events = []
                agent = Agent(model, olist_registry(catalog), PROMPT, session=session)
                result = await agent.run(question, on_event=events.append)
                if result.status != "completed" or not result.evidence:
                    raise RuntimeError(result.reason)
                if [r[1:3] for r in result.evidence[0]["data"]["rows"]] != [old, new]:
                    raise RuntimeError("两期样本量或延迟数不符")
                if result.usage.missing_turns or result.usage.prompt_tokens is None:
                    raise RuntimeError("未收齐模型用量")
                inputs.append(result.usage.prompt_tokens)
                duration = events[-1].elapsed_ms
                chat = sum(e.data["duration_ms"] for e in events if e.kind == "model.succeeded")
                tools = [e.data["duration_ms"] for e in events if e.kind == "tool.succeeded"]
                elapsed += duration
                model_time += chat
                print(question, "输入", inputs[-1], "轮次", result.turns, "总毫秒", duration,
                      "模型毫秒", chat, "各工具毫秒", tools, flush=True)
    print("总输入", sum(inputs), "后两轮", sum(inputs[1:]), "模型耗时占比", f"{model_time/elapsed:.1%}")


if __name__ == "__main__":
    asyncio.run(run())
