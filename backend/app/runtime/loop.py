"""模型决定动作，LangGraph 调度规划、执行、核验和修订。"""

import asyncio
import json
from dataclasses import asdict, dataclass, field
from time import monotonic
from typing import Protocol

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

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


@dataclass
class Progress:
    """可序列化的控制状态，工具实现、模型客户端和事件回调留在图外。"""

    question: str
    history: list[dict]
    scope: dict = field(default_factory=dict)
    version: int = 0
    gaps: list[str] = field(default_factory=list)
    feedback: str = ""
    last_count: int = 0
    rejected: str = ""
    assistant: dict | None = None
    status: str = ""
    reason: str = ""
    answer: str = ""


class RunGraph:
    """单张图负责调度，节点一次只做一种工作。"""

    def __init__(self, state: State, model: ChatModel, registry: ToolRegistry,
                 policy: Policy, budget: Budget):
        self.state, self.model, self.registry = state, model, registry
        self.policy, self.budget = policy, budget
        self.schemas = policy.schemas(registry)
        self.calls = CallHistory()
        self.prompt = state.messages[0]["content"]
        self.progress = Progress(state.messages[-1]["content"], state.messages[1:-1])

    def compile(self):
        builder = StateGraph(Progress)

        def node(action):
            async def invoke(values: Progress):
                self.progress = values
                target = await action()
                return Command(update=asdict(self.progress), goto=target)
            return invoke

        for action in (self.plan, self.decide, self.tools, self.verify, self.revise):
            builder.add_node(action.__name__, node(action))
        builder.add_edge(START, "plan")
        return builder.compile()

    def finish(self, status: str, reason: str, answer: str) -> str:
        p = self.progress
        p.status, p.reason, p.answer = status, reason, answer
        return END

    async def structured(self, stage: str, messages: list[dict]) -> str:
        response, _ = await request_turn(self.state, self.model, [], self.budget, stage=stage, messages=messages)
        return response["content"]

    async def plan(self) -> str:
        p = self.progress
        if self.registry.planner:
            try:
                p.scope = await self.registry.planner(p.question, p.history, lambda m: self.structured("planner", m))
            except InvalidPlan:
                return self.finish("failed", "invalid_plan", "任务范围格式错误，未执行工具。")
            except NeedsInput as exc:
                return self.finish("needs_input", "clarification", str(exc))
            self.state.messages[0] = {"role": "system", "content": self.prompt +
                                      "\n本次任务范围 " + json.dumps(p.scope, ensure_ascii=False)}
            p.version += 1
            self.state.emit("plan.created", mode=p.scope["mode"], revision=p.version)
        return "decide"

    async def decide(self) -> str:
        p, state = self.progress, self.state
        if state.turns >= self.budget.max_turns:
            return self.finish("stopped", "turn_limit", "已达到最大模型轮数，未生成最终回答。")
        # 补查命中缺口后直接复审。仅余最后一轮时，把它留给已经具备交付条件的报告。
        if (self.registry.verifier and self.registry.reviewer and len(state.evidence) > p.last_count
                and (p.gaps or state.turns + 1 == self.budget.max_turns)):
            ready = self.registry.verifier(p.scope, state.evidence, set(p.gaps))
            if ready.answer and ready.answer != p.rejected:
                p.assistant = None
                return "verify"
        p.assistant, calls = await request_turn(state, self.model, self.schemas, self.budget)
        if calls:
            return "tools"
        if not state.evidence:
            return self.finish("failed", "no_evidence", "没有成功的计算结果，无法确认回答。")
        if not self.registry.verifier:
            return self.finish("completed", "answered", p.assistant["content"])
        return "verify"

    async def tools(self) -> str:
        p, state = self.progress, self.state
        _, calls = parse_turn(p.assistant)
        code = "interrupted"
        try:
            if state.calls + len(calls) > self.budget.max_calls:
                code = "call_limit"
                return self.finish("stopped", code, "调用次数将超过预算，未执行本批工具。")
            receipts = await execute_batch(calls, state, self.registry, self.policy, self.budget, self.calls)
            if receipts is None:
                code = "repeated_batch"
                return self.finish("stopped", code, "本批请求均已有结果或不可重试，已停止重复执行。")
            state.messages.append(p.assistant)
            p.assistant = None
            for call, receipt in zip(calls, receipts, strict=True):
                state.messages.append(call.reply(receipt.content))
                if receipt.evidence is not None:
                    if self.registry.dataset_version:
                        receipt.evidence["dataset_version"] = self.registry.dataset_version
                    state.evidence.append(receipt.evidence)
            code = "batch_returned"
        finally:
            state.emit("turn.finished", stage="agent", batch_size=len(calls), code=code)
        for receipt in receipts:
            if receipt.question is not None:
                return self.finish("needs_input", "clarification", receipt.question)
        return "decide"

    async def verify(self) -> str:
        p, state = self.progress, self.state
        if p.feedback and len(state.evidence) == p.last_count:
            return self.finish("failed", "insufficient_evidence", p.feedback)
        review = self.registry.verifier(p.scope, state.evidence, set(p.gaps))
        if review.answer and self.registry.reviewer:
            if review.answer == p.rejected:
                return self.finish("failed", "insufficient_evidence", p.feedback)
            if state.turns >= self.budget.max_turns:
                return self.finish("stopped", "turn_limit", "轮次不足，未完成模型审查。")
            candidate = review
            try:
                review = await self.registry.reviewer(p.question, p.history, p.scope, candidate,
                                                      lambda m: self.structured("verifier", m))
            except InvalidVerdict:
                state.emit("verification.failed", code="invalid_verdict")
                return self.finish("failed", "invalid_verdict", "审查结果或证据编号无效，未交付报告。")
            if review.feedback:
                p.rejected = candidate.answer
                p.gaps.append(review.code)
        if review.answer:
            state.emit("verification.passed", code=review.code, fact_sources=review.sources)
            return self.finish("completed", "answered", review.answer)
        state.emit("verification.failed", code=review.code)
        if review.clarification:
            return self.finish("needs_input", review.code, review.clarification)
        if not review.feedback:
            return self.finish("failed", "verification_rejected", "候选报告与现有证据不一致，未交付。")
        if state.turns == self.budget.max_turns or state.calls == self.budget.max_calls:
            return self.finish("failed", "insufficient_evidence", review.feedback)
        p.reason, p.feedback, p.last_count = review.code, review.feedback, len(state.evidence)
        return "revise"

    async def revise(self) -> str:
        p = self.progress
        p.version += 1
        self.state.emit("plan.revised", revision=p.version, code=p.reason,
                        depends_on=list(range(1, p.last_count + 1)))
        if p.assistant is not None:
            self.state.messages.append(p.assistant)
            p.assistant = None
        self.state.messages.append({
            "role": "user", "content": "本次任务证据不足，请补查后再结束。" + p.feedback,
        })
        return "decide"


async def run_loop(state: State, model: ChatModel, registry: ToolRegistry,
                   policy: Policy, budget: Budget) -> RunResult:
    runner = RunGraph(state, model, registry, policy, budget)
    graph = runner.compile()
    values = await graph.ainvoke(asdict(runner.progress), {"recursion_limit": 6 * budget.max_turns + 8})
    return state.result(values["status"], values["reason"], values["answer"])
