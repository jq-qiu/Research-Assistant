"""从运行事件中筛选性能指标，持久化时排除业务正文及模型生成的标识符。"""

import json
from typing import TextIO

from .events import Event


_FIELDS = {
    "message_count", "batch_size", "tool_index", "duration_ms", "queue_ms", "result_chars", "context_chars",
    "code", "reason", "calls", "turns", "revision", "history_pairs", "usage",
    "prompt_tokens", "completion_tokens", "total_tokens", "stage",
}


def write_trace(event: Event, file: TextIO) -> None:
    data = {key: event.data[key] for key in event.data if key in _FIELDS}
    if event.kind.startswith("tool.") and event.data.get("code") != "not_allowed":
        data["name"] = event.data["name"]
    record = {
        "run_id": event.run_id, "seq": event.seq, "turn": event.turn,
        "elapsed_ms": event.elapsed_ms, "kind": event.kind, "data": data,
    }
    print(json.dumps(record, ensure_ascii=False), file=file, flush=True)
