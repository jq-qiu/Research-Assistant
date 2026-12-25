"""每次运行独享的状态，工具执行结果与外部事件分离。"""

from dataclasses import asdict, dataclass, field
from sqlite3 import Connection
from time import monotonic
from uuid import uuid4

from app.models.usage import RunUsage, TokenUsage

from .events import Event, EventSink


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: str
    reason: str
    answer: str
    turns: int
    calls: int
    evidence: tuple[dict, ...]
    usage: RunUsage


@dataclass
class State:
    messages: list[dict] = field(repr=False)
    sink: EventSink
    run_id: str = field(default_factory=lambda: uuid4().hex)
    started: float = field(default_factory=monotonic)
    seq: int = 0
    turns: int = 0
    calls: int = 0
    evidence: list[dict] = field(default_factory=list)
    token_records: list[TokenUsage] = field(default_factory=list)
    session_name: str | None = None
    session_revision: int = 0
    working_memory: dict = field(default_factory=dict)
    results_db: Connection | None = field(default=None, repr=False)
    question: str = ""

    def record_usage(self, usage: TokenUsage, stage: str) -> None:
        self.token_records.append(usage)
        self.emit("model.usage", stage=stage, **asdict(usage))

    @property
    def usage(self) -> RunUsage:
        # 单价可选，由部署方通过环境变量配置（元/千 token）；未配置则 cost 为 None。
        import os
        def price(name):
            raw = os.environ.get(name)
            try:
                return float(raw) if raw is not None else None
            except ValueError:
                return None
        return RunUsage.summarize(self.token_records, self.turns,
                                  prompt_price=price("LLM_PROMPT_PRICE_PER_1K"),
                                  completion_price=price("LLM_COMPLETION_PRICE_PER_1K"))

    def emit(self, kind: str, **data) -> None:
        self.seq += 1
        elapsed = round((monotonic() - self.started) * 1000)
        self.sink(Event(self.run_id, self.seq, self.turns, elapsed, kind, data))

    def result(self, status: str, reason: str, answer: str) -> RunResult:
        return RunResult(self.run_id, status, reason, answer,
                         self.turns, self.calls, tuple(self.evidence), self.usage)
