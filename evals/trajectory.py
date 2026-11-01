"""轨迹匹配：按任务要求判断调查顺序是否合法，不依赖第三方库。

四种模式：
- strict   严格顺序，允许在必需项之间出现额外调用
- unordered 不关心顺序，只要求必需项都出现
- subset   轨迹必须包含所有必需项（顺序不限）
- super    轨迹只允许出现必需项，不允许额外调用

额外规则：forbidden 列表中的工具不允许出现。
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Expectation:
    required: tuple[str, ...] = ()
    mode: str = "unordered"
    forbidden: tuple[str, ...] = ()
    args: dict[str, dict] = field(default_factory=dict)

    def __post_init__(self):
        if self.mode not in {"strict", "unordered", "subset", "super"}:
            raise ValueError(f"未知轨迹匹配模式：{self.mode}")


def _names(trajectory):
    return [step["name"] if isinstance(step, dict) else str(step) for step in trajectory]


def _args_match(trajectory, args):
    for name, expected in args.items():
        matched = False
        for step in trajectory:
            if isinstance(step, dict) and step.get("name") == name:
                actual = step.get("arguments", {})
                if all(actual.get(k) == v for k, v in expected.items()):
                    matched = True
                    break
        if not matched:
            return False
    return True


def match(trajectory, expectation: Expectation):
    """返回 (是否通过, 原因)。trajectory 为按顺序的工具调用列表。"""
    names = _names(trajectory)
    if any(name in expectation.forbidden for name in names):
        bad = next(name for name in names if name in expectation.forbidden)
        return False, f"出现禁止的调用：{bad}"
    if expectation.mode == "strict":
        position = 0
        for name in names:
            if position < len(expectation.required) and name == expectation.required[position]:
                position += 1
        if position != len(expectation.required):
            return False, f"必需调用未按顺序出现：{expectation.required}"
    elif expectation.mode in {"unordered", "subset"}:
        for name in expectation.required:
            if name not in names:
                return False, f"缺少必需调用：{name}"
    elif expectation.mode == "super":
        extra = [name for name in names if name not in expectation.required]
        if extra:
            return False, f"出现多余调用：{sorted(set(extra))}"
        for name in expectation.required:
            if name not in names:
                return False, f"缺少必需调用：{name}"
    if expectation.args and not _args_match(trajectory, expectation.args):
        return False, "调用参数不匹配"
    return True, ""
