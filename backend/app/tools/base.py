"""工具参数声明与受控结果。"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class NeedsInput(Exception):
    """需要用户澄清，消息可直接展示给用户。"""

    def __init__(self, message: str, *, resume_scope: dict | None = None):
        super().__init__(message)
        self.resume_scope = resume_scope


class ToolError(Exception):
    """可由模型修正的业务参数错误，只携带安全提示。"""


class MissingEvidence(ToolError):
    """依赖的结果可能在下个批次就绪，不应把本次拒绝永久缓存。"""


@dataclass(frozen=True)
class Output:
    summary: str
    data: dict
    preview: dict | None = None


@dataclass(frozen=True)
class EvidenceContext:
    """限于当前问题和上一批已提交的结果，不向工具开放可变运行状态。"""

    question: str
    evidence: tuple[dict, ...]


@dataclass(frozen=True)
class Tool[T: Arguments]:
    name: str
    description: str
    parameters: type[T]
    handler: Callable[[T], Awaitable[Output]] | Callable[[T, EvidenceContext], Awaitable[Output]]
    read_only: bool = True
    evidence: bool = True
    # 同步任务转入线程后，协程超时不代表后台任务已结束。
    retry_on_timeout: bool = True
    uses_evidence: bool = False
    page_reader: str | None = None
    # 有固定任务参数时，模型只能填写此处声明的剩余字段。
    model_input: type[Arguments] | None = None

    def __post_init__(self):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", self.name):
            raise ValueError("工具名称无效")

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": (self.model_input or self.parameters).model_json_schema(),
            },
        }
