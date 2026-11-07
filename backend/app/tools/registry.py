"""工具名与实际实现之间的映射。"""

from collections.abc import Callable
from dataclasses import dataclass

from .base import Tool


@dataclass(frozen=True)
class Review:
    """证据齐全时交付核算后的答案，缺证据时向模型返回补查要求。"""

    code: str
    answer: str = ""
    feedback: str = ""


type Verifier = Callable[[str, list[dict]], Review]


class ToolRegistry:
    def __init__(self, *tools: Tool, verifier: Verifier | None = None):
        self._tools: dict[str, Tool] = {}
        self.verifier = verifier
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"重复注册工具 {tool.name}")
        self._tools[tool.name] = tool

    def __iter__(self):
        return iter(self._tools.values())

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)
