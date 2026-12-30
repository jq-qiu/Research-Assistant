"""工具名与实际实现之间的映射。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .base import Tool


class InvalidVerdict(Exception):
    """审查协议出错，不把模型原文放进事件、会话或最终答案。"""


class MalformedVerdict(InvalidVerdict):
    """审查响应格式无法解析。仅在明确区分格式错误的审查器中允许一次重取。"""

    def __init__(self, code: str = "malformed_verdict"):
        super().__init__(code)
        self.code = code


class InvalidPlan(Exception):
    """任务规划的结构无效，禁止继续执行。"""


class RepairablePlan(InvalidPlan):
    """规划器可依据本地错误码重新提取任务，不转发无效计划原文。

    detail 只放结构校验的字段位置与约束，用于纠正提示，不进事件与会话。
    """

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Review:
    """证据齐全时交付核算后的答案，缺证据时向模型返回补查要求。"""

    code: str
    answer: str = ""
    feedback: str = ""
    facts: tuple[dict, ...] = ()
    sources: tuple[tuple[int, ...], ...] = ()
    clarification: str = ""
    checks: tuple[dict, ...] = ()

type Verifier = Callable[[dict, list[dict], set[str]], Review]
type Schedule = Callable[[dict, list[dict], set[str]], list[dict]]

type AskModel = Callable[[list[dict]], Awaitable[str]]
type Planner = Callable[[str, list[dict], dict, AskModel], Awaitable[dict]]
type Reviewer = Callable[[str, list[dict], dict, Review, AskModel], Awaitable[Review]]


class ToolRegistry:
    def __init__(self, *tools: Tool, planner: Planner | None = None, verifier: Verifier | None = None,
                 reviewer: Reviewer | None = None, schedule: Schedule | None = None,
                 dataset_version: str | None = None, compact: Callable[[str], str] | None = None,
                 remember: Callable[[dict, list[dict]], dict] | None = None,
                 recall_mode: Callable[[str], str | None] | None = None,
                 scope_only: Callable[[str, dict], bool] | None = None,
                 locked_filters: dict[str, str] | None = None,
                 submit_when: Callable[[dict, list[dict]], bool] | None = None):
        self._tools: dict[str, Tool] = {}
        self.dataset_version = dataset_version
        self.locked_filters = dict(locked_filters or {})
        self.compact = compact
        self.remember = remember
        self.recall_mode = recall_mode
        self.scope_only = scope_only
        self.planner = planner
        self.schedule = schedule
        self.submit_when = submit_when
        self.verifier = verifier
        self.reviewer = reviewer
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
