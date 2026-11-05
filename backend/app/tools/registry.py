"""工具名与实际实现之间的映射。"""

from .base import Tool


class ToolRegistry:
    def __init__(self, *tools: Tool):
        self._tools: dict[str, Tool] = {}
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
