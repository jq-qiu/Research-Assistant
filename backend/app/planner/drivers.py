"""用两期分组数据生成一个可复查的比率变化假设。"""

from dataclasses import dataclass
from fractions import Fraction


@dataclass(frozen=True)
class Driver:
    label: str
    contribution: Fraction
    remaining: tuple[tuple[int, int], tuple[int, int]]

    @property
    def comparable(self) -> bool:
        return all(n > 0 for n, _ in self.remaining)


def leading_group(totals: list, groups: list) -> Driver | None:
    """从已对账的组中取同向净贡献最大的一组，并独立计算剔除后的样本数和命中数。"""
    (_, n0, h0), (_, n1, h1) = (row[:3] for row in totals)
    change = Fraction(h1, n1) - Fraction(h0, n0)
    if not change or not groups:
        return None
    candidates = [
        Driver(label, Fraction(b, n1) - Fraction(a, n0), ((n0 - n, h0 - a), (n1 - k, h1 - b)))
        for label, n, a, k, b in groups
    ]
    # 并列时保留查询返回的第一组，保证重建计划时结果一致。
    return max(candidates, key=lambda group: group.contribution * change)
