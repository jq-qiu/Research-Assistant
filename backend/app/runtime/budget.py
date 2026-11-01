"""单次运行的限额。每轮开始前检查轮次，每批调用在派发前整体检查。"""

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Budget:
    max_turns: int = 8
    max_calls: int = 12
    max_parallel: int = 3
    max_tokens: int = 1536
    max_result_chars: int = 12000
    max_context_chars: int = 24000
    timeout: float = 120
    tool_timeout: float = 10
    max_history_pairs: int = 4
    max_history_chars: int = 6000

    def __post_init__(self):
        for value in (self.max_turns, self.max_calls, self.max_parallel,
                      self.max_tokens, self.max_result_chars, self.max_context_chars,
                      self.max_history_pairs, self.max_history_chars):
            if type(value) is not int or value < 1:
                raise ValueError("轮次、调用次数、并发数和内容上限必须为正整数")
        for limit in (self.timeout, self.tool_timeout):
            if not math.isfinite(limit) or limit <= 0:
                raise ValueError("超时必须为有限正数")
