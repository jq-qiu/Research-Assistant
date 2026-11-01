"""一次性执行与实时事件流共用同一条执行路径。"""

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from pathlib import Path

from app.context.history import recent_messages
from app.memory.session import Session, SessionError
from app.models.client import ModelError
from app.tools.registry import ToolRegistry

from .budget import Budget
from .checkpoint import CheckpointError, account_for_run, open_checkpoint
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
    checkpoint_dir: Path | None = None

    async def run(self, question: str = "", *, on_event: EventSink | None = None,
                  resume_id: str | None = None, run_id: str | None = None) -> RunResult:
        # 后台调度器可以预先分配运行编号，在模型启动前将其返回给调用者。
        if run_id is not None and (resume_id is not None or not re.fullmatch("[a-f0-9]{32}", run_id)):
            raise ValueError("新任务需要独立且有效的运行 ID")
        if resume_id is not None and (not self.checkpoint_dir or not re.fullmatch("[a-f0-9]{32}", resume_id)):
            raise ValueError("恢复任务需要检查点目录及有效的运行 ID")
        if resume_id is None and not question.strip():
            raise ValueError("请输入分析问题")
        state = State([{"role": "system", "content": self.system_prompt}], on_event or (lambda _: None))
        state.question = question
        state.run_id = resume_id or run_id or state.run_id
        try:
            async with open_checkpoint(self.checkpoint_dir, state.run_id, bool(resume_id)) as saver:
                with account_for_run(self.checkpoint_dir, state, bool(resume_id)):
                    return await self._execute(state, saver, bool(resume_id))
        except CheckpointError as exc:
            result = state.result("failed", "checkpoint_error", str(exc))
            self._publish(state, result)
            return result

    @staticmethod
    def _publish(state: State, result: RunResult):
        state.emit(f"run.{result.status}", reason=result.reason, answer=result.answer,
                   turns=result.turns, calls=result.calls, usage=result.usage.as_dict())

    async def _execute(self, state: State, saver, resume: bool) -> RunResult:
        if not resume:
            state.emit("run.started")
        cancelled_during_commit = False
        try:
            async with asyncio.timeout(self.budget.timeout):
                if self.session:
                    state.session_name = self.session.name
                    revision, pairs, memory = await asyncio.to_thread(self.session.read, self.budget.max_history_pairs)
                    state.session_revision = revision
                    if not resume and self.registry.remember:
                        if self.registry.recall_mode and (mode := self.registry.recall_mode(state.question)):
                            memory = await asyncio.to_thread(self.session.recall, mode, revision)
                            pairs = []
                        state.working_memory = memory
                if self.session and not resume:
                    limit = self.budget.max_history_chars
                    if state.working_memory and self.registry.scope_only and self.registry.scope_only(
                            state.question, state.working_memory):
                        history = []
                        state.emit("history.truncated", code="scope_only")
                    else:
                        history = recent_messages(pairs, limit, self.registry.compact)
                        if pairs and sum(map(len, pairs[0])) > limit:
                            state.emit("history.truncated", code="scope_only" if history else "unavailable")
                            if not history:
                                raise MissingHistory
                    state.messages.extend(history)
                    state.emit("session.loaded", session=self.session.name,
                               revision=revision, history_pairs=len(history) // 2)
                state.messages.append({"role": "user", "content": state.question})
                result = await run_loop(state, self.model, self.registry, self.policy, self.budget,
                                        saver=saver, resume=resume)
            if self.session and result.status == "completed":
                # 提交前响应取消。一旦移交写线程，等待真实写入结果，再通知调用方取消。
                await asyncio.sleep(0)
                write = asyncio.create_task(asyncio.to_thread(
                    self.session.append, state.session_revision, state.run_id, state.question, result.answer,
                    state.working_memory,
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
                                  "上轮问答过长，无法确认追问范围。请另开会话并明确筛选条件和指标。")
        except TimeoutError:
            result = state.result("stopped", "deadline", "运行超出总时间预算。")
        except ModelError as exc:
            result = state.result("failed", "model_error", str(exc))
        except ProtocolError as exc:
            result = state.result("failed", "protocol_error", str(exc))
        except SessionError as exc:
            result = state.result("failed", "session_error", str(exc))
        except CheckpointError as exc:
            result = state.result("failed", "checkpoint_error", str(exc))
        except asyncio.CancelledError:
            state.emit("run.cancelled", usage=state.usage.as_dict())
            raise
        # 会话写入成功后再发布完成事件，避免失败或冲突时误报成功。
        self._publish(state, result)
        if cancelled_during_commit:
            raise asyncio.CancelledError
        return result

    async def stream(self, question: str = "", *, resume_id: str | None = None) -> AsyncIterator[Event]:
        queue: asyncio.Queue[Event | None] = asyncio.Queue()

        async def produce():
            try:
                await self.run(question, on_event=queue.put_nowait, resume_id=resume_id)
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
