"""单一模型循环。模型决定动作，运行时控制权限、预算和消息配对。"""

import asyncio
import json
from time import monotonic
from typing import Protocol

from app.models.usage import UsageSink
from app.tools.base import NeedsInput
from app.tools.registry import InvalidPlan, InvalidVerdict, ToolRegistry

from .budget import Budget
from .executor import CallHistory, execute_batch
from .messages import Call, parse_turn
from .policy import Policy
from .state import RunResult, State


class ChatModel(Protocol):
    async def chat(self, messages: list[dict], *, tools: list[dict],
                   max_tokens: int, on_usage: UsageSink, json_output: bool) -> dict: ...


async def request_turn(state: State, model: ChatModel, schemas: list[dict],
                       budget: Budget, *, stage: str = "agent",
                       messages: list[dict] | None = None) -> tuple[dict, list[Call]]:
    structured = stage != "agent"
    messages = messages if structured else list(state.messages)
    state.turns += 1
    state.emit("turn.started", stage=stage)
    state.emit("model.started", stage=stage, message_count=len(messages))
    started = monotonic()
    kind = "model.failed"
    try:
        message = await model.chat(messages, tools=schemas, max_tokens=budget.max_tokens,
                                   json_output=structured, on_usage=lambda u: state.record_usage(u, stage))
        response = parse_turn(message)
        if stage == "planner" and response[1]:
            raise InvalidPlan
        if stage == "verifier" and response[1]:
            raise InvalidVerdict
        kind = "model.succeeded"
        return response
    except asyncio.CancelledError:
        kind = "model.cancelled"
        raise
    finally:
        state.emit(kind, stage=stage, duration_ms=round((monotonic() - started) * 1000))
        if kind != "model.succeeded" or not response[1]:
            state.emit("turn.finished", stage=stage, batch_size=0, code=kind)


async def run_loop(state: State, model: ChatModel, registry: ToolRegistry,
                   policy: Policy, budget: Budget) -> RunResult:
    schemas = policy.schemas(registry)
    question = state.messages[-1]["content"]
    history = state.messages[1:-1]

    async def structured(stage: str, messages: list[dict]) -> str:
        response, _ = await request_turn(state, model, [], budget, stage=stage, messages=messages)
        return response["content"]

    plan = None
    gaps = set()
    if registry.planner:
        try:
            plan = await registry.planner(question, history, lambda m: structured("planner", m))
        except InvalidPlan:
            return state.result("failed", "invalid_plan", "任务范围格式错误，未执行工具。")
        except NeedsInput as exc:
            return state.result("needs_input", "clarification", str(exc))
        state.messages[0] = {"role": "system", "content": state.messages[0]["content"] +
                             "\n本次任务范围 " + json.dumps(plan.scope, ensure_ascii=False)}
        state.emit("plan.created", mode=plan.scope["mode"])

    history_calls = CallHistory()
    last_feedback = ""
    last_evidence_count = 0
    rejected_report = ""
    while state.turns < budget.max_turns:
        # 补查命中缺口后直接复审。仅余最后一轮时，把它留给已经具备交付条件的报告。
        pending = None
        if (plan and registry.reviewer and len(state.evidence) > last_evidence_count
                and (gaps or state.turns + 1 == budget.max_turns)):
            ready = plan.verify(state.evidence, gaps)
            if ready.answer and ready.answer != rejected_report:
                pending = ready
        if pending:
            assistant, calls = None, []
        else:
            assistant, calls = await request_turn(state, model, schemas, budget)
        if not calls:
            if not state.evidence:
                return state.result("failed", "no_evidence", "没有成功的计算结果，无法确认回答。")
            if not plan:
                return state.result("completed", "answered", assistant["content"])

            # 同一份被退回的报告不得通过反复请求审查碰运气。
            if last_feedback and len(state.evidence) == last_evidence_count:
                return state.result("failed", "insufficient_evidence", last_feedback)
            review = pending or plan.verify(state.evidence, gaps)
            if review.answer and registry.reviewer:
                if review.answer == rejected_report:
                    return state.result("failed", "insufficient_evidence", last_feedback)
                if state.turns >= budget.max_turns:
                    return state.result("stopped", "turn_limit", "轮次不足，未完成模型审查。")
                candidate = review
                try:
                    review = await registry.reviewer(question, history, plan.scope, candidate,
                                                     lambda m: structured("verifier", m))
                except InvalidVerdict:
                    state.emit("verification.failed", code="invalid_verdict")
                    return state.result("failed", "invalid_verdict", "审查结果或证据编号无效，未交付报告。")
                if review.feedback:
                    rejected_report = candidate.answer
                    gaps.add(review.code)
            if review.answer:
                state.emit("verification.passed", code=review.code, fact_sources=review.sources)
                return state.result("completed", "answered", review.answer)

            state.emit("verification.failed", code=review.code)
            if review.clarification:
                return state.result("needs_input", review.code, review.clarification)
            if not review.feedback:
                return state.result("failed", "verification_rejected", "候选报告与现有证据不一致，未交付。")
            if state.turns == budget.max_turns or state.calls == budget.max_calls:
                return state.result("failed", "insufficient_evidence", review.feedback)
            last_feedback, last_evidence_count = review.feedback, len(state.evidence)
            if assistant is not None:
                state.messages.append(assistant)
            state.messages.append({
                "role": "user", "content": "本次任务证据不足，请补查后再结束。" + review.feedback,
            })
            continue

        # 即使整批拒绝、异常或取消也要关闭已开始的轮次。
        code = "interrupted"
        try:
            if state.calls + len(calls) > budget.max_calls:
                code = "call_limit"
                return state.result("stopped", code, "调用次数将超过预算，未执行本批工具。")
            receipts = await execute_batch(calls, state, registry, policy, budget, history_calls)
            if receipts is None:
                code = "repeated_batch"
                return state.result("stopped", code, "本批请求均已有结果或不可重试，已停止重复执行。")
            state.messages.append(assistant)
            for call, receipt in zip(calls, receipts, strict=True):
                state.messages.append(call.reply(receipt.content))
                if receipt.evidence is not None:
                    if registry.dataset_version:
                        receipt.evidence["dataset_version"] = registry.dataset_version
                    state.evidence.append(receipt.evidence)
            code = "batch_returned"
        finally:
            state.emit("turn.finished", stage="agent", batch_size=len(calls), code=code)
        for receipt in receipts:
            if receipt.question is not None:
                return state.result("needs_input", "clarification", receipt.question)
    return state.result("stopped", "turn_limit", "已达到最大模型轮数，未生成最终回答。")
