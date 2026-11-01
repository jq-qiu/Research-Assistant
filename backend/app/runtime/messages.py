"""解析模型动作，并按原始调用 ID 回传工具消息。"""

import json
import re
from dataclasses import dataclass


class ProtocolError(Exception):
    pass


@dataclass(frozen=True)
class Call:
    id: str
    name: str
    arguments: str

    def fingerprint(self) -> tuple[str, str]:
        try:
            value = json.dumps(json.loads(self.arguments), sort_keys=True)
        except (ValueError, RecursionError):
            value = self.arguments
        return self.name, value

    def as_request(self) -> dict:
        return {"id": self.id, "type": "function",
                "function": {"name": self.name, "arguments": self.arguments}}

    def reply(self, content: str) -> dict:
        return {"role": "tool", "tool_call_id": self.id, "content": content}


def parse_turn(message: dict) -> tuple[dict, list[Call]]:
    if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
        raise ProtocolError("模型消息角色无效")
    raw = message.get("tool_calls")
    if raw is not None and not isinstance(raw, list):
        raise ProtocolError("工具调用必须为数组")
    if not raw:
        text = message.get("content")
        if not isinstance(text, str) or not text.strip():
            raise ProtocolError("模型回复为空")
        return {"role": "assistant", "content": text.strip()}, []

    # 先验证整个批次，避免调用 ID 不可配对时部分工具已经运行。
    calls, seen = [], set()
    for item in raw:
        try:
            fn = item["function"]
            call = Call(item["id"], fn["name"], fn["arguments"])
            if (item["type"] != "function" or not isinstance(call.id, str)
                    or not call.id.strip() or len(call.id) > 256 or call.id in seen
                    or not isinstance(call.name, str) or not re.fullmatch(r"[\w-]{1,64}", call.name)
                    or not isinstance(call.arguments, str) or len(call.arguments) > 8192):
                raise ProtocolError("工具调用格式或 ID 无效")
        except (TypeError, KeyError):
            raise ProtocolError("工具调用缺少必要字段") from None
        seen.add(call.id)
        calls.append(call)
    assistant = {"role": "assistant", "content": None, "tool_calls": [c.as_request() for c in calls]}
    return assistant, calls
