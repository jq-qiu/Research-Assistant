"""一次性执行与实时事件流共用同一条执行路径。"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass

from app.context.history import recent_messages
from app.memory.session import Session, SessionError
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
    session: Session | None = None

    async def run(self, question: str, *, on_event: EventSink | None = None) -> RunResult:
        if not question.strip():
            raise ValueError("请输入分析问题")
        state = State([{"role": "system", "content": self.system_prompt}], on_event or (lambda _: None))
        state.emit("run.started")
        cancelled_during_commit = False
        try:
            async with asyncio.timeout(self.budget.timeout):
                if self.session:
                    revision, pairs = await asyncio.to_thread(self.session.load, self.budget.max_history_pairs)
                    limit = self.budget.max_history_chars
                    history = recent_messages(pairs, limit, self.registry.compact)
                    if pairs and sum(map(len, pairs[0])) > limit:
                        state.emit("history.truncated", code="scope_only" if history else "unavailable")
                        if not history:
                            raise MissingHistory
                    state.messages.extend(history)
                    state.emit("session.loaded", session=self.session.name,
                               revision=revision, history_pairs=len(history) // 2)
                state.messages.append({"role": "user", "content": question})
                result = await run_loop(state, self.model, self.registry, self.policy, self.budget)
            if self.session and result.status == "completed":
                # 提交前响应取消。一旦移交写线程，等待真实写入结果，再通知调用方取消。
                await asyncio.sleep(0)
                write = asyncio.create_task(asyncio.to_thread(
                    self.session.append, revision, state.run_id, question, result.answer,
                ))
                while not write.done():
                    try:
                        await asyncio.shield(write)
                    except asyncio.CancelledError:
                        if write.cancelled():
                            raise
                        cancelled_during_commit = True
                write.result()
        except MissingHistory:
            result = state.result("needs_input", "history_limit",
                                  "上轮问答过长，无法确认追问范围。请另开会话并明确月份和指标。")
        except TimeoutError:
            result = state.result("stopped", "deadline", "运行超出总时间预算。")
        except ModelError as exc:
            result = state.result("failed", "model_error", str(exc))
        except ProtocolError as exc:
            result = state.result("failed", "protocol_error", str(exc))
        except SessionError as exc:
            result = state.result("failed", "session_error", str(exc))
        except asyncio.CancelledError:
            state.emit("run.cancelled", usage=asdict(state.usage))
            raise
        # 等会话写入成功后再发布完成事件，避免失败或冲突时误报成功。
        state.emit(f"run.{result.status}", reason=result.reason, answer=result.answer,
                   turns=result.turns, calls=result.calls, usage=asdict(result.usage))
        if cancelled_during_commit:
            raise asyncio.CancelledError
        return result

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


class MissingHistory(Exception):
    """最近一轮没有可放入预算的指代信息。"""
