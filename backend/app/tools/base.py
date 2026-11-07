"""工具参数声明与受控结果。"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class NeedsInput(Exception):
    """需要用户澄清，消息可直接展示给用户。"""


class ToolError(Exception):
    """可由模型修正的业务参数错误，只携带安全提示。"""


@dataclass(frozen=True)
class Output:
    summary: str
    data: dict


@dataclass(frozen=True)
class Tool[T: Arguments]:
    name: str
    description: str
    parameters: type[T]
    handler: Callable[[T], Awaitable[Output]]
    read_only: bool = True
    evidence: bool = True
    # 同步任务转入线程后，协程超时不代表后台任务已结束。
    retry_on_timeout: bool = True

    def __post_init__(self):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", self.name):
            raise ValueError("工具名称无效")

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters.model_json_schema(),
            },
        }
