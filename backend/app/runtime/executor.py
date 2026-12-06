"""有限并发执行独立的只读工具，按调用顺序交付结果。"""

import asyncio
import json
from dataclasses import dataclass, replace
from time import monotonic

from pydantic import ValidationError

from app.tools.base import EvidenceContext, MissingEvidence, NeedsInput, Output, ToolError
from app.tools.registry import ToolRegistry

from .budget import Budget
from .messages import Call
from .policy import Policy
from .state import State


@dataclass(frozen=True)
class Receipt:
    content: str
    evidence: dict | None = None
    question: str | None = None
    error: str | None = None
    retryable: bool = False


type Fingerprint = tuple[str, str]


class CallHistory:
    """仅在一次运行内有效，复用已返回的消息，不把缓存再次计入证据。"""

    def __init__(self):
        self.finished: dict[Fingerprint, Receipt] = {}
        self.retry: set[Fingerprint] = set()


async def execute_batch(calls: list[Call], state: State, registry: ToolRegistry,
                        policy: Policy, budget: Budget, history: CallHistory, inputs: dict) -> list[Receipt] | None:
    slots = asyncio.Semaphore(budget.max_parallel)
    referenceable = any(tool.uses_evidence for tool in registry)
    context = EvidenceContext(state.question, tuple(state.evidence))

    async def execute(call: Call, index: int, key: Fingerprint) -> Receipt:
        identity = {"name": call.name, "call_id": call.id}
        trace = {**identity, "tool_index": index}
        started = None

        def duration() -> int:
            return round((monotonic() - started) * 1000) if started is not None else 0

        def reject(code: str, hint: str, *, retryable: bool = False) -> Receipt:
            state.emit("tool.failed", **trace, duration_ms=duration(), code=code, summary=hint)
            payload = {"ok": False, "error": code, "hint": hint}
            return Receipt(json.dumps(payload, ensure_ascii=False),
                           question=hint if code == "needs_input" else None, error=code, retryable=retryable)

        tool = registry.get(call.name)
        if tool is None or not policy.permits(tool):
            return reject("not_allowed", "工具不可用，请选择已提供的只读工具")
        try:
            if tool.model_input:
                if tool.name not in inputs:
                    return reject("missing_plan", "缺少已确认的任务定义，不能执行。")
                supplied = tool.model_input.model_validate_json(call.arguments).model_dump()
                arguments = tool.parameters.model_validate(supplied | inputs[tool.name])
            else:
                arguments = tool.parameters.model_validate_json(call.arguments)
        except ValidationError:
            return reject("invalid_arguments", "参数不符合工具定义，请核对字段名、类型和取值范围")

        queued = monotonic()
        async with slots:
            trace["queue_ms"] = round((monotonic() - queued) * 1000)
            state.emit("tool.started", **trace)
            started = monotonic()
            try:
                async with asyncio.timeout(budget.tool_timeout):
                    # 依赖只能指向已提交批次的证据，不能读取并发任务的半成品。
                    output: Output = (await tool.handler(arguments, context)
                                      if tool.uses_evidence else await tool.handler(arguments))
                reply = {"ok": True, "summary": output.summary, "data": output.data}
                if referenceable and tool.evidence:
                    # 为本批次可能出现的最长编号预留空间，避免添加引用后超出预算。
                    reply["evidence_id"] = len(state.evidence) + len(calls)
                content = json.dumps(reply, ensure_ascii=False, allow_nan=False)
                if len(content) > budget.max_result_chars:
                    return reject("result_limit", "结果过大，请缩小查询范围")
                result_chars = len(content)
                # 先核对完整结果的上限。无权读取分页时保留原始返回，避免交付无法补看的截断结果。
                if output.preview is not None and tool.page_reader and tool.evidence:
                    reader = registry.get(tool.page_reader)
                    if reader and policy.permits(reader):
                        preview = json.dumps({**reply, "data": output.preview}, ensure_ascii=False, allow_nan=False)
                        if len(preview) < result_chars:
                            content = preview
            except asyncio.CancelledError:
                state.emit("tool.cancelled", **trace, duration_ms=duration())
                raise
            except NeedsInput as exc:
                return reject("needs_input", str(exc))
            except MissingEvidence as exc:
                return reject("missing_evidence", str(exc), retryable=True)
            except ToolError as exc:
                return reject("bad_request", str(exc))
            except TimeoutError:
                if tool.read_only and tool.retry_on_timeout and key not in history.retry:
                    history.retry.add(key)
                    return reject("timeout", "工具超时，可用相同参数再试一次或缩小范围", retryable=True)
                return reject("timeout", "工具超时，请缩小范围或停止")
            except Exception:
                # 私有异常可能含路径、数据行或凭据，禁止原样送给模型。
                return reject("execution_error", "工具执行失败，无法使用本次结果")

            state.emit("tool.succeeded", **trace, summary=output.summary,
                       duration_ms=duration(), result_chars=result_chars, context_chars=len(content))
            evidence = None
            if tool.evidence:
                evidence = {**identity, "arguments": arguments.model_dump(mode="json"),
                            "summary": output.summary, "data": output.data}
            return Receipt(content, evidence)

    keys = [call.fingerprint() for call in calls]
    if all(key in history.finished for key in keys):
        return None
    # 先按原始顺序选出每个请求的首次调用，避免同一批内启动两份相同计算。
    pending = {}
    state.calls += len(calls)
    async with asyncio.TaskGroup() as group:
        for i, (call, key) in enumerate(zip(calls, keys, strict=True), 1):
            if key not in history.finished and key not in pending:
                pending[key] = group.create_task(execute(call, i, key))

    results = []
    seen = dict(history.finished)
    evidence_id = len(state.evidence)
    for i, (call, key) in enumerate(zip(calls, keys, strict=True), 1):
        if key in seen:
            cached = seen[key]
            state.emit("tool.reused", name=call.name, call_id=call.id, tool_index=i, code=cached.error)
            results.append(Receipt(cached.content, error=cached.error))
            continue
        receipt = pending[key].result()
        if referenceable and receipt.evidence is not None:
            # 批次结束后按请求顺序编号。缓存命中沿用原编号，不新增证据。
            evidence_id += 1
            payload = json.loads(receipt.content)
            payload["evidence_id"] = evidence_id
            receipt = replace(receipt, content=json.dumps(payload, ensure_ascii=False))
        results.append(receipt)
        seen[key] = receipt
        # 某个步骤的暂时禁用不应阻断前置任务完成后的合法请求。
        if not receipt.retryable and receipt.error != "not_allowed":
            history.finished[key] = receipt
    return results
