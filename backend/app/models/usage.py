"""只统计服务返回的对话用量。缓存和推理明细已计入输入或输出。"""

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class TokenUsage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int

    @classmethod
    def parse(cls, raw: object) -> "TokenUsage | None":
        if not isinstance(raw, dict):
            return None
        prompt, completion = raw.get("prompt_tokens"), raw.get("completion_tokens")
        if any(type(n) is not int or n < 0 for n in (prompt, completion)):
            return None
        total = raw.get("total_tokens", prompt + completion)
        if type(total) is not int or total != prompt + completion:
            return None
        return cls(prompt, completion, total)


type UsageSink = Callable[[TokenUsage], None]


@dataclass(frozen=True)
class RunUsage:
    reported_turns: int
    missing_turns: int
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None

    @classmethod
    def summarize(cls, records: list[TokenUsage], turns: int) -> "RunUsage":
        if not records:
            return cls(0, turns, None, None, None)
        prompt = sum(item.prompt_tokens for item in records)
        completion = sum(item.completion_tokens for item in records)
        return cls(len(records), turns - len(records), prompt, completion, prompt + completion)
