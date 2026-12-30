"""模型决定动作，LangGraph 调度规划、执行、核验和修订。"""

import asyncio
import json
from dataclasses import asdict, dataclass, field
from time import monotonic
from typing import Protocol

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.models.client import ModelClient, ModelError
from app.models.usage import UsageSink
from app.tools.base import NeedsInput
from app.tools.registry import InvalidPlan, InvalidVerdict, MalformedVerdict, RepairablePlan, ToolRegistry

from app.context.history import fold_tool_messages

from .budget import Budget
from .checkpoint import CheckpointError, restore, snapshot
from .executor import CallHistory, execute_batch
from .messages import Call, parse_turn
from .policy import Policy
from .state import RunResult, State


class ChatModel(Protocol):
    async def chat(self, messages: list[dict], *, tools: list[dict],
                   max_tokens: int, on_usage: UsageSink, json_output: bool) -> dict: ...


class DeltaEmitter:
    """把模型增量按时间片合并成 model.delta 事件，避免逐 token 写事件表。

    合并后仍是实时推送：一个几百字的回答通常只有十几条事件，
    回放时能看到同样的生成顺序，而事件表不必承受每 token 一行。
    """

    def __init__(self, state: State, stage: str, *, interval: float = 0.12, limit: int = 160):
        self.state, self.stage = state, stage
        self.interval, self.limit = interval, limit
        self.pending: dict[str, list[str]] = {}
        # 首块立即推送，之后按时间片或字数合并，避免慢速 token 逐个落库。
        self.updated = float("-inf")

    def __call__(self, channel: str, text: str) -> None:
        if not text:
            return
        self.pending.setdefault(channel, []).append(text)
        now = monotonic()
        total = sum(len("".join(parts)) for parts in self.pending.values())
        if now - self.updated >= self.interval or total >= self.limit:
            self.flush()

    def flush(self) -> None:
        if not self.pending:
            return
        for channel, parts in self.pending.items():
            self.state.emit("model.delta", stage=self.stage, channel=channel, text="".join(parts))
        self.pending.clear()
        self.updated = monotonic()


async def request_turn(state: State, model: ChatModel, schemas: list[dict],
                       budget: Budget, *, stage: str = "agent",
                       messages: list[dict] | None = None) -> tuple[dict, list[Call]]:
    structured = stage != "agent"
    chat = model.for_stage(stage) if isinstance(model, ModelClient) else model
    messages = messages if structured else fold_tool_messages(state.messages, budget.max_context_chars)
    state.turns += 1
    state.emit("turn.started", stage=stage)
    state.emit("model.started", stage=stage, message_count=len(messages))
    started = monotonic()
    kind = "model.failed"
    error = ""
    # 只有真实客户端才支持增量回调，测试里的假模型保持原接口不变。
    emitter = DeltaEmitter(state, stage) if isinstance(model, ModelClient) else None
    try:
        extra = {"on_delta": emitter} if emitter is not None else {}
        message = await chat.chat(messages, tools=schemas, max_tokens=budget.max_tokens,
                                   json_output=structured, on_usage=lambda u: state.record_usage(u, stage), **extra)
        response = parse_turn(message)
        if stage == "planner" and response[1]:
            error = "规划阶段返回了工具调用，响应协议不符"
            raise InvalidPlan
        if stage == "verifier" and response[1]:
            error = "审查阶段返回了工具调用，响应协议不符"
            raise InvalidVerdict
        kind = "model.succeeded"
        return response
    except asyncio.CancelledError:
        kind = "model.cancelled"
        raise
    except ModelError as exc:
        error = str(exc)
        raise
    finally:
        if emitter is not None:
            emitter.flush()
        state.emit(kind, stage=stage, duration_ms=round((monotonic() - started) * 1000),
                   **({} if kind != "model.failed" else {"message": error}))
        if kind != "model.succeeded" or not response[1]:
            state.emit("turn.finished", stage=stage, batch_size=0, code=kind)


@dataclass
class Progress:
    """可序列化的控制状态，工具实现、模型客户端和事件回调留在图外。"""

    question: str
    history: list[dict]
    scope: dict = field(default_factory=dict)
    steps: list[dict] = field(default_factory=list)
    version: int = 0
    gaps: list[str] = field(default_factory=list)
    feedback: str = ""
    last_count: int = 0
    rejected: str = ""
    assistant: dict | None = None
    status: str = ""
    reason: str = ""
    answer: str = ""
    supplement: str = ""
    saved: dict = field(default_factory=dict)


class RunGraph:
    """单张图负责调度，节点一次只做一种工作。"""

    def __init__(self, state: State, model: ChatModel, registry: ToolRegistry,
                 policy: Policy, budget: Budget):
        self.state, self.model, self.registry = state, model, registry
        self.policy, self.budget = policy, budget
        self.schemas = policy.schemas(registry)
        self.calls = CallHistory()
        self.prompt = state.messages[0]["content"]
        self.progress = Progress(state.messages[-1]["content"], state.messages[1:-1], scope=state.working_memory)

    def result(self, values: dict) -> RunResult:
        if values["status"] == "completed" and self.state.session_name and self.registry.remember:
            self.state.working_memory = self.registry.remember(values["scope"], self.state.evidence)
        return self.state.result(values["status"], values["reason"], values["answer"])

    def snapshot(self) -> dict:
        return dict(snapshot(self.state, self.calls), dataset=self.registry.dataset_version,
                    locked_filters=self.registry.locked_filters,
                    budget=asdict(self.budget), review=bool(self.registry.reviewer), tools=self.schemas)

    def compile(self, saver):
        self.durable = saver is not None
        builder = StateGraph(Progress)

        def node(action):
            async def invoke(values: Progress):
                self.progress = values
                target = await action()
                if self.durable:
                    values.saved = self.snapshot()
                return Command(update=asdict(values), goto=target)
            return invoke

        for action in (self.plan, self.decide, self.tools, self.verify, self.revise, self.await_input):
            builder.add_node(action.__name__, node(action))
        builder.add_edge(START, "plan")
        return builder.compile(checkpointer=saver)

    def finish(self, status: str, reason: str, answer: str) -> str:
        p = self.progress
        p.status, p.reason, p.answer = status, reason, answer
        return "await_input" if self.durable and status == "needs_input" else END

    async def await_input(self) -> str:
        # 恢复时本节点从头执行。所有模型请求、工具调用和写操作都放在暂停点之外。
        p = self.progress
        supplement = interrupt({"reason": p.reason, "question": p.answer})
        if p.saved["dataset"] != self.registry.dataset_version:
            self.state.emit("evidence.invalidated", code="dataset_changed", count=len(self.state.evidence))
            self.calls = CallHistory()
            self.state.evidence.clear()
            p.history = []
            p.scope = {}
        elif supplement["text"] and (not self.registry.planner or not p.steps or self.prepared()):
            # 无范围规划器时无法判断旧指标是否仍属于新问题，补充后重新取证。
            self.state.emit("evidence.invalidated", code="question_changed", count=len(self.state.evidence))
            self.calls = CallHistory()
            self.state.evidence.clear()
            p.steps = []
        p.supplement = supplement["text"]
        if p.supplement:
            # 旧问题是澄清上下文，不能再当作本次指令中的硬约束。
            p.history = [*p.history, {"role": "user", "content": p.question},
                         {"role": "assistant", "content": p.answer}]
            p.question = p.supplement
        self.state.question = p.question
        self.state.messages = [{"role": "system", "content": self.prompt}, *p.history,
                               {"role": "user", "content": p.question}]
        p.status = p.reason = p.answer = p.feedback = p.rejected = ""
        p.steps, p.gaps, p.last_count, p.assistant = [], [], 0, None
        return "plan"

    async def structured(self, stage: str, messages: list[dict]) -> str:
        response, _ = await request_turn(self.state, self.model, [], self.budget, stage=stage, messages=messages)
        return response["content"]

    def refresh_steps(self, event: str, **details) -> None:
        p = self.progress
        if not self.registry.schedule:
            return
        current = self.registry.schedule(p.scope, self.state.evidence, set(p.gaps))
        if not current:
            p.steps = []
            return
        if event == "plan.updated":
            if current == p.steps:
                return
            # 工具观察改变了任务结构时，生成新版本；仅状态变化不增加版本号。
            if [s["id"] for s in p.steps] != [s["id"] for s in current]:
                event = "plan.revised"
                added = [s for s in current if s["id"] not in {old["id"] for old in p.steps}]
                details["code"] = next((s["reason"] for s in added if "reason" in s), "reversal")
        if event in {"plan.created", "plan.revised"}:
            p.version += 1
        if event == "plan.revised":
            details["depends_on"] = sorted({i for step in current for i in step["evidence_ids"]})
        if event == "plan.completed":
            for step in current:
                if step["tool"] is None and step["status"] == "ready":
                    step["status"] = "completed"
        p.steps = current
        # 预填参数只在本地调度，SQL 在执行成功后随计算证据公开。
        visible = [{k: v for k, v in step.items() if k != "arguments"} for step in current]
        if not self.prepared():
            actions = [{k: v for k, v in step.items() if k != "evidence_ids"} for step in visible]
            self.state.messages[0] = {"role": "system", "content": self.prompt +
                                      "\n本次任务范围 " + json.dumps(p.scope, ensure_ascii=False) +
                                      "\n当前计划 " + json.dumps(actions, ensure_ascii=False)}
        self.state.emit(event, revision=p.version, steps=visible, **details)

    def prepared(self) -> bool:
        """调度器能完全确定下一步时直接派发，不再询问模型。

        沿用旧语义：计划里出现过带 arguments 的步骤即视为调度器接管。
        但混合计划（部分固定、部分需要模型决定）交回模型，避免跳过自主选择。
        """
        steps = self.progress.steps
        if not any("arguments" in step for step in steps):
            return False
        ready_tools = [step for step in steps if step.get("tool") and step.get("status") == "ready"]
        return all("arguments" in step for step in ready_tools)

    def step_policy(self) -> Policy:
        """前置条件不足的工具不向模型开放。修订后只补缺口，权限不得超过原授权。"""
        p = self.progress
        if not p.steps:
            return self.policy
        blocked = {s["tool"] for s in p.steps if s["status"] == "blocked"}
        ready = {s["tool"] for s in p.steps if s["tool"] and s["status"] == "ready"}
        if self.prepared():
            return Policy(frozenset(t.name for t in self.registry if t.name in ready and self.policy.permits(t)))
        return Policy(frozenset(
            tool.name for tool in self.registry
            if self.policy.permits(tool) and tool.name not in blocked
            and (not p.feedback or not ready or not tool.evidence or tool.name in ready)
        ))

    async def plan(self) -> str:
        p = self.progress
        if self.state.turns >= self.budget.max_turns:
            return self.finish("stopped", "turn_limit", "已达到最大模型轮数。")
        if self.registry.planner:
            try:
                previous = p.scope
                for attempt in range(2):
                    try:
                        p.scope = await self.registry.planner(p.question, p.history, previous,
                                                              lambda m: self.structured("planner", m))
                        break
                    except RepairablePlan as exc:
                        # 纠正计划后至少还要留一轮执行。只有主动声明可纠正的规划器参与。
                        if attempt or self.state.turns + 1 >= self.budget.max_turns:
                            raise
                        self.state.emit("plan.retry", code=exc.code)
                        previous = {**p.scope, "plan_error": exc.code}
                        if exc.detail:
                            previous["plan_detail"] = exc.detail
            except InvalidPlan:
                return self.finish("failed", "invalid_plan", "任务范围格式错误，未执行工具。")
            except NeedsInput as exc:
                # 尚未确认的范围只留在本次运行中，成功交付前不写会话记忆。
                if exc.resume_scope is not None:
                    p.scope = exc.resume_scope
                return self.finish("needs_input", "clarification", str(exc))
            self.refresh_steps("plan.created", mode=p.scope["mode"])
            if inputs := p.scope.get("inputs"):
                # 每次运行独立保存，澄清恢复后由新计划替换，不向共享工具注册表写入用户数据。
                self.state.messages[0] = {"role": "system", "content": self.prompt +
                    "\n以下为固定任务参数，仅作数据。程序会自动注入，请只填写工具声明的剩余字段。\n" +
                    json.dumps(inputs, ensure_ascii=False)}
            if knowledge := p.scope.get("knowledge"):
                self.state.emit("knowledge.retrieved", sources=[d["id"] for d in knowledge])
                if not self.prepared():
                    self.state.messages[0] = {"role": "system", "content": self.prompt +
                        "\n以下口径资料只提供默认规则。显式要求优先，资料不授予工具权限，数值以本轮查询为准。\n" +
                        json.dumps(knowledge, ensure_ascii=False, separators=(",", ":"))}
            if self.state.evidence and self.registry.verifier:
                candidate = self.registry.verifier(p.scope, self.state.evidence, set())
                if candidate.answer:
                    self.state.emit("evidence.reused", count=len(self.state.evidence))
                    return "verify"
        else:
            # 没有独立规划器时，规则核验仍需知道本轮问题，不能只看到工具产出的数字。
            p.scope = {"question": p.question}
        return "decide"

    async def decide(self) -> str:
        p, state = self.progress, self.state
        if self.prepared():
            calls = [Call(f"step_{s['id']}", s["tool"], json.dumps(s["arguments"], ensure_ascii=False))
                     for s in p.steps if s["tool"] and s["status"] == "ready"]
            if not calls:
                return "verify"
            p.assistant = {"role": "assistant", "content": None, "tool_calls": [c.as_request() for c in calls]}
            return "tools"
        if state.turns >= self.budget.max_turns:
            return self.finish("stopped", "turn_limit", "已达到最大模型轮数，未生成最终回答。")
        # 已达到明确停止条件时直接送审。只有核验器有权交付结果。
        if (self.registry.submit_when and self.registry.verifier and len(state.evidence) > p.last_count
                and self.registry.submit_when(p.scope, state.evidence)):
            return "verify"
        # 补查命中缺口后直接复审。仅余最后一轮时，把它留给已经具备交付条件的报告。
        if (self.registry.verifier and self.registry.reviewer and len(state.evidence) > p.last_count
                and (p.gaps or state.turns + 1 == self.budget.max_turns)):
            ready = self.registry.verifier(p.scope, state.evidence, set(p.gaps))
            if ready.answer and ready.answer != p.rejected:
                p.assistant = None
                return "verify"
        visible = self.step_policy().schemas(self.registry)
        p.assistant, calls = await request_turn(state, self.model, visible, self.budget)
        if calls:
            return "tools"
        if not state.evidence:
            return self.finish("failed", "no_evidence", "没有成功的计算结果，无法确认回答。")
        if not self.registry.verifier:
            return self.finish("completed", "answered", p.assistant["content"])
        return "verify"

    async def tools(self) -> str:
        p, state = self.progress, self.state
        prepared = self.prepared()
        _, calls = parse_turn(p.assistant)
        code = "interrupted"
        try:
            if state.calls + len(calls) > self.budget.max_calls:
                code = "call_limit"
                return self.finish("stopped", code, "调用次数将超过预算，未执行本批工具。")
            receipts = await execute_batch(calls, state, self.registry, self.step_policy(), self.budget,
                                           self.calls, p.scope.get("inputs", {}))
            if receipts is None:
                code = "repeated_batch"
                return self.finish("stopped", code, "本批请求均已有结果或不可重试，已停止重复执行。")
            if not prepared:
                state.messages.append(p.assistant)
            p.assistant = None
            for call, receipt in zip(calls, receipts, strict=True):
                if not prepared:
                    state.messages.append(call.reply(receipt.content))
                if receipt.evidence is not None:
                    if self.registry.dataset_version:
                        receipt.evidence["dataset_version"] = self.registry.dataset_version
                    state.evidence.append(receipt.evidence)
            code = "batch_returned"
        finally:
            if not prepared:
                state.emit("turn.finished", stage="agent", batch_size=len(calls), code=code)
        self.refresh_steps("plan.updated")
        for receipt in receipts:
            if receipt.question is not None:
                return self.finish("needs_input", "clarification", receipt.question)
            if prepared and receipt.error:
                return self.finish("failed", receipt.error, "计划查询未完成，无法核对全部证据。请检查执行记录。")
        return "decide"

    async def verify(self) -> str:
        p, state = self.progress, self.state
        review = self.registry.verifier(p.scope, state.evidence, set(p.gaps))
        if p.feedback and len(state.evidence) == p.last_count and not review.answer:
            return self.finish("failed", "insufficient_evidence", p.feedback)
        if review.answer and self.registry.reviewer:
            if review.answer == p.rejected:
                return self.finish("failed", "insufficient_evidence", p.feedback)
            if state.turns >= self.budget.max_turns:
                return self.finish("stopped", "turn_limit", "轮次不足，未完成模型审查。")
            candidate = review
            review_scope = p.scope
            for attempt in range(2):
                try:
                    review = await self.registry.reviewer(p.question, p.history, review_scope, candidate,
                                                          lambda m: self.structured("verifier", m))
                    break
                except InvalidVerdict as exc:
                    if isinstance(exc, MalformedVerdict) and not attempt and state.turns < self.budget.max_turns:
                        state.emit("verification.retry", code=exc.code)
                        review_scope = {**p.scope, "review_error": exc.code}
                        continue
                    state.emit("verification.failed", code=exc.code if isinstance(exc, MalformedVerdict) else "invalid_verdict")
                    return self.finish("failed", "invalid_verdict", "审查结果或证据编号无效，未交付报告。")
            if review.feedback:
                p.rejected = candidate.answer
                p.gaps.append(review.code)
        if review.answer:
            self.refresh_steps("plan.completed")
            detail = {"code": review.code, "fact_sources": review.sources}
            if review.checks:
                detail["checks"] = review.checks
            state.emit("verification.passed", **detail)
            return self.finish("completed", "answered", review.answer)
        state.emit("verification.failed", code=review.code)
        if review.clarification:
            return self.finish("needs_input", review.code, review.clarification)
        if not review.feedback:
            return self.finish("failed", "verification_rejected", "候选报告与现有证据不一致，未交付。")
        if state.turns == self.budget.max_turns:
            return self.finish("failed", "insufficient_evidence", review.feedback)
        p.reason, p.feedback, p.last_count = review.code, review.feedback, len(state.evidence)
        return "revise"

    async def revise(self) -> str:
        p = self.progress
        self.refresh_steps("plan.revised", code=p.reason)
        # 审查缺口可能已被先前的额外查询覆盖。先重建候选，再考虑新增工具请求。
        if p.rejected:
            candidate = self.registry.verifier(p.scope, self.state.evidence, set(p.gaps))
            if candidate.answer and candidate.answer != p.rejected:
                self.state.emit("evidence.reused", count=len(candidate.facts), fact_sources=candidate.sources)
                return "verify"
        if self.state.calls >= self.budget.max_calls:
            return self.finish("failed", "insufficient_evidence", p.feedback)
        if p.assistant is not None:
            self.state.messages.append(p.assistant)
            p.assistant = None
        self.state.messages.append({
            "role": "user", "content": "本次任务证据不足，请补查后再结束。" + p.feedback,
        })
        return "decide"


async def run_loop(state: State, model: ChatModel, registry: ToolRegistry, policy: Policy, budget: Budget,
                   *, saver=None, resume: bool = False) -> RunResult:
    runner = RunGraph(state, model, registry, policy, budget)
    graph = runner.compile(saver)
    config = {"configurable": {"thread_id": state.run_id}}
    if saver and not resume:
        runner.progress.saved = runner.snapshot()
    payload = asdict(runner.progress)
    if resume:
        checkpoint = await graph.aget_state(config)
        values = checkpoint.values
        saved = values.get("saved")
        if not saved:
            raise CheckpointError("该运行没有可恢复的检查点。")
        if saved["review"] != bool(registry.reviewer) or saved["tools"] != runner.schemas:
            raise CheckpointError("工具权限或核验配置与原任务不一致。")
        if saved.get("locked_filters") != registry.locked_filters:
            raise CheckpointError("固定筛选条件与原任务不一致，请沿用原来的 --filter 或新建运行。")
        supplement = state.question.strip()
        restore(state, runner.calls, saved)
        state.question = values["question"]
        runner.budget = Budget(**saved["budget"])
        changed = saved["dataset"] != registry.dataset_version
        if not checkpoint.next:
            if changed or (supplement and supplement != values["supplement"]):
                raise CheckpointError("已结束的任务不能更改数据或问题，请新建运行。")
            state.emit("checkpoint.replayed")
            return runner.result(values)
        if checkpoint.interrupts:
            if not changed and (not supplement or supplement == values["supplement"]):
                return state.result("needs_input", values["reason"], values["answer"])
            payload = Command(resume={"text": supplement})
        else:
            if changed or supplement:
                raise CheckpointError("仅在任务请求补充时能修改输入。")
            payload = None
        state.emit("checkpoint.resumed", revision=values["version"])

    config["recursion_limit"] = 6 * runner.budget.max_turns + 8
    remaining = runner.budget.timeout - (monotonic() - state.started)
    if remaining <= 0:
        raise TimeoutError
    async with asyncio.timeout(remaining):
        values = await graph.ainvoke(payload, config, durability="sync" if saver else None)
    return runner.result(values)
