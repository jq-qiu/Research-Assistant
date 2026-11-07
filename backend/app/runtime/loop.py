"""单一模型循环。模型决定动作，运行时控制权限、预算和消息配对。"""

from typing import Protocol

from app.models.usage import UsageSink
from app.tools.registry import ToolRegistry

from .budget import Budget
from .executor import execute_batch
from .messages import parse_turn
from .policy import Policy
from .state import RunResult, State


class ChatModel(Protocol):
    async def chat(self, messages: list[dict], *, tools: list[dict],
                   max_tokens: int, on_usage: UsageSink) -> dict: ...


async def run_loop(state: State, model: ChatModel, registry: ToolRegistry,
                   policy: Policy, budget: Budget) -> RunResult:
    schemas = policy.schemas(registry)
    previous = None
    while state.turns < budget.max_turns:
        state.turns += 1
        state.emit("turn.started")
        message = await model.chat(list(state.messages), tools=schemas,
                                   max_tokens=budget.max_tokens, on_usage=state.record_usage)
        assistant, calls = parse_turn(message)
        if not calls:
            state.emit("turn.finished", batch_size=0)
            if not state.evidence:
                return state.result("failed", "no_evidence", "没有成功的计算结果，无法确认回答。")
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
