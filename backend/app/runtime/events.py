"""只向使用方发送公开状态，不记录原始消息、参数或异常正文。"""

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    run_id: str
    seq: int
    turn: int
    elapsed_ms: int
    kind: str
    data: dict


type EventSink = Callable[[Event], None]
