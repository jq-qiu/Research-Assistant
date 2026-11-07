"""有限并发执行独立的只读工具，按调用顺序交付结果。"""

import asyncio
import json
from dataclasses import dataclass
from time import monotonic

from pydantic import ValidationError

from app.tools.base import NeedsInput, Output, ToolError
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


async def execute_batch(calls: list[Call], state: State, registry: ToolRegistry,
                        policy: Policy, budget: Budget) -> list[Receipt]:
    slots = asyncio.Semaphore(budget.max_parallel)

    async def execute(call: Call, index: int) -> Receipt:
        identity = {"name": call.name, "call_id": call.id}
        trace = {**identity, "tool_index": index}
        started = None

        def duration() -> int:
            return round((monotonic() - started) * 1000) if started is not None else 0

        def reject(code: str, hint: str) -> Receipt:
            state.emit("tool.failed", **trace, duration_ms=duration(), code=code, summary=hint)
            payload = {"ok": False, "error": code, "hint": hint}
            return Receipt(json.dumps(payload, ensure_ascii=False),
                           question=hint if code == "needs_input" else None)

        tool = registry.get(call.name)
        if tool is None or not policy.permits(tool):
            return reject("not_allowed", "工具不可用，请选择已提供的只读工具")
        try:
            arguments = tool.parameters.model_validate_json(call.arguments)
        except ValidationError:
            return reject("invalid_arguments", "参数不符合工具定义，请核对字段名、类型和月份格式")

        queued = monotonic()
        async with slots:
            trace["queue_ms"] = round((monotonic() - queued) * 1000)
            state.emit("tool.started", **trace)
            started = monotonic()
            try:
                async with asyncio.timeout(budget.tool_timeout):
                    output: Output = await tool.handler(arguments)
                content = json.dumps({"ok": True, "summary": output.summary, "data": output.data},
                                     ensure_ascii=False, allow_nan=False)
                if len(content) > budget.max_result_chars:
                    return reject("result_limit", "结果过大，请缩小月份范围")
            except asyncio.CancelledError:
                state.emit("tool.cancelled", **trace, duration_ms=duration())
                raise
            except NeedsInput as exc:
                return reject("needs_input", str(exc))
            except ToolError as exc:
                return reject("bad_request", str(exc))
            except TimeoutError:
                return reject("timeout", "工具超时，请缩小范围或停止")
            except Exception:
                # 私有异常可能含路径、数据行或凭据，禁止原样送给模型。
                return reject("execution_error", "工具执行失败，无法使用本次结果")

            state.emit("tool.succeeded", **trace, summary=output.summary,
                       duration_ms=duration(), result_chars=len(content))
            evidence = None
            if tool.evidence:
                evidence = {**identity, "arguments": arguments.model_dump(mode="json"),
                            "summary": output.summary, "data": output.data}
            return Receipt(content, evidence)

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(execute(call, i)) for i, call in enumerate(calls, 1)]
    return [task.result() for task in tasks]
