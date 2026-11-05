"""一次性执行与实时事件流共用同一条执行路径。"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass

from app.models.client import ModelError
from app.tools.registry import ToolRegistry

from .budget import Budget
from .events import Event, EventSink
from .loop import ChatModel, run_loop
from .messages import ProtocolError
from .policy import Policy
from .state import RunResult, State


@dataclass(frozen=True)
class Agent:
    model: ChatModel
    registry: ToolRegistry
    system_prompt: str
    budget: Budget = Budget()
    policy: Policy = Policy()

    async def run(self, question: str, *, on_event: EventSink | None = None) -> RunResult:
        if not question.strip():
            raise ValueError("请输入分析问题")
        state = State([
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": question},
        ], on_event or (lambda _: None))
        state.emit("run.started")
        try:
            async with asyncio.timeout(self.budget.timeout):
                return await run_loop(state, self.model, self.registry, self.policy, self.budget)
        except TimeoutError:
            return state.finish("stopped", "deadline", "运行超出总时间预算。")
        except ModelError as exc:
            return state.finish("failed", "model_error", str(exc))
        except ProtocolError as exc:
            return state.finish("failed", "protocol_error", str(exc))
        except asyncio.CancelledError:
            state.emit("run.cancelled")
            raise

    async def stream(self, question: str) -> AsyncIterator[Event]:
        queue: asyncio.Queue[Event | None] = asyncio.Queue()

        async def produce():
            try:
                await self.run(question, on_event=queue.put_nowait)
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(produce())
        try:
            while (event := await queue.get()) is not None:
                yield event
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if not task.cancelled():
                task.result()
