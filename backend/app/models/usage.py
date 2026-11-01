"""只统计服务返回的对话用量。缓存和推理明细已计入输入或输出。"""

from collections.abc import Callable
from dataclasses import asdict, dataclass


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
    # 成本计量：单价由部署方按所用模型配置（元/千 token）；未配置时为 None，不代表免费。
    prompt_price: float | None = None
    completion_price: float | None = None

    @property
    def cost(self) -> float | None:
        if self.prompt_tokens is None or self.prompt_price is None or self.completion_price is None:
            return None
        return (self.prompt_tokens * self.prompt_price + self.completion_tokens * self.completion_price) / 1000

    def as_dict(self) -> dict:
        """事件/接口里随 usage 一起对外，方便前端显示成本（asdict 不含 property）。"""
        data = asdict(self)
        data["cost"] = self.cost
        return data

    @classmethod
    def summarize(cls, records: list[TokenUsage], turns: int, *,
                  prompt_price: float | None = None, completion_price: float | None = None) -> "RunUsage":
        if not records:
            return cls(0, turns, None, None, None, prompt_price, completion_price)
        prompt = sum(item.prompt_tokens for item in records)
        completion = sum(item.completion_tokens for item in records)
        return cls(len(records), turns - len(records), prompt, completion, prompt + completion,
                   prompt_price, completion_price)
