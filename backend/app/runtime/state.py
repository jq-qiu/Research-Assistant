"""每次运行独享的状态，工具执行结果与外部事件分离。"""

from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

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

    def emit(self, kind: str, **data) -> None:
        self.seq += 1
        elapsed = round((monotonic() - self.started) * 1000)
        self.sink(Event(self.run_id, self.seq, self.turns, elapsed, kind, data))

    def finish(self, status: str, reason: str, answer: str) -> RunResult:
        self.emit(f"run.{status}", reason=reason, answer=answer,
                  turns=self.turns, calls=self.calls)
        return RunResult(self.run_id, status, reason, answer,
                         self.turns, self.calls, tuple(self.evidence))
