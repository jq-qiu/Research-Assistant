"""单一模型循环。模型决定动作，运行时控制权限、预算和消息配对。"""

import asyncio
from time import monotonic
from typing import Protocol

from app.models.usage import UsageSink
from app.tools.registry import ToolRegistry

from .budget import Budget
from .executor import execute_batch
from .messages import Call, parse_turn
from .policy import Policy
from .state import RunResult, State


class ChatModel(Protocol):
    async def chat(self, messages: list[dict], *, tools: list[dict],
                   max_tokens: int, on_usage: UsageSink) -> dict: ...


async def request_turn(state: State, model: ChatModel, schemas: list[dict],
                       budget: Budget) -> tuple[dict, list[Call]]:
    state.emit("model.started", message_count=len(state.messages))
    started = monotonic()
    kind = "model.failed"
    try:
        message = await model.chat(list(state.messages), tools=schemas,
                                   max_tokens=budget.max_tokens, on_usage=state.record_usage)
        response = parse_turn(message)
        kind = "model.succeeded"
        return response
    except asyncio.CancelledError:
        kind = "model.cancelled"
        raise
    finally:
        state.emit(kind, duration_ms=round((monotonic() - started) * 1000))


async def run_loop(state: State, model: ChatModel, registry: ToolRegistry,
                   policy: Policy, budget: Budget) -> RunResult:
    schemas = policy.schemas(registry)
    question = state.messages[-1]["content"]
    previous = None
    last_gap = None
    while state.turns < budget.max_turns:
        state.turns += 1
        state.emit("turn.started")
        assistant, calls = await request_turn(state, model, schemas, budget)
        if not calls:
            state.emit("turn.finished", batch_size=0)
            if not state.evidence:
                return state.result("failed", "no_evidence", "没有成功的计算结果，无法确认回答。")
            if registry.verifier:
                review = registry.verifier(question, state.evidence)
                if review.feedback:
                    state.emit("verification.failed", code=review.code)
                    gap = (review.code, len(state.evidence))
                    if gap == last_gap or state.turns == budget.max_turns or state.calls == budget.max_calls:
                        return state.result("failed", "insufficient_evidence", review.feedback)
                    last_gap = gap
                    state.messages.extend([assistant, {
                        "role": "user", "content": "本次任务证据不足，请补查后再结束。" + review.feedback,
                    }])
                    continue
                state.emit("verification.passed", code=review.code)
                return state.result("completed", "answered", review.answer)
            return state.result("completed", "answered", assistant["content"])

        # 超额批次整体拒绝，避免先执行一部分才发现没有剩余预算。
        if state.calls + len(calls) > budget.max_calls:
            return state.result("stopped", "call_limit", "调用次数将超过预算，未执行本批工具。")
        fingerprint = sorted(c.fingerprint() for c in calls)
        if fingerprint == previous:
            return state.result("stopped", "repeated_batch", "连续两轮请求相同，已停止重复执行。")
        previous = fingerprint
        state.calls += len(calls)
        state.messages.append(assistant)
        receipts = await execute_batch(calls, state, registry, policy, budget)
        for call, receipt in zip(calls, receipts, strict=True):
            state.messages.append(call.reply(receipt.content))
            if receipt.evidence is not None:
                state.evidence.append(receipt.evidence)
        state.emit("turn.finished", batch_size=len(calls))
        for receipt in receipts:
            if receipt.question is not None:
                return state.result("needs_input", "clarification", receipt.question)
    return state.result("stopped", "turn_limit", "已达到最大模型轮数，未生成最终回答。")
