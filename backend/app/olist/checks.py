"""核验结论的等级。区分独立复算、一致性对账和没有来源的检查。"""

from typing import Literal

PASSED: Literal["passed"] = "passed"
FAILED: Literal["failed"] = "failed"
NOT_AVAILABLE: Literal["not_available"] = "not_available"
NOT_APPLICABLE: Literal["not_applicable"] = "not_applicable"

LEVELS = (PASSED, FAILED, NOT_AVAILABLE, NOT_APPLICABLE)


def entry(name, level, detail=""):
    if level not in LEVELS:
        raise ValueError(f"未知核验等级：{level}")
    return {"name": name, "level": level, "detail": detail}


def independent(name, matched, detail=""):
    """对独立来源逐对象复算：有差异即失败，没有检查对象时不算通过。"""
    return entry(name, PASSED if matched else FAILED, detail)


def consistency(name, matched, detail=""):
    """内部一致性对账：只能证明与汇总/对账规则一致，不等于独立复算。"""
    return entry(name, PASSED if matched else FAILED, f"一致性对账 {detail}".strip())


def missing(name, detail=""):
    return entry(name, NOT_AVAILABLE, detail)


def unused(name, detail=""):
    return entry(name, NOT_APPLICABLE, detail)
