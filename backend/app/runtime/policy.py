"""同一份策略控制模型可见的工具和执行时的许可。"""

from dataclasses import dataclass

from app.tools.base import Tool
from app.tools.registry import ToolRegistry


@dataclass(frozen=True)
class Policy:
    allowed: frozenset[str] | None = None

    def permits(self, tool: Tool) -> bool:
        return tool.read_only and (self.allowed is None or tool.name in self.allowed)

    def schemas(self, registry: ToolRegistry) -> list[dict]:
        return [tool.schema() for tool in registry if self.permits(tool)]
