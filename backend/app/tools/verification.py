"""校验转化率任务的证据覆盖范围，由结构化字段生成可核对的分析结论。"""

import re

from app.planner.steps import findings

from .registry import Review


def compact_report(answer: str) -> str:
    """仅从报告开头连续的总体行提取月份，不复制历史数值或分组标签。"""
    months = []
    for line in answer.splitlines():
        match = re.fullmatch(r"([0-9]{4}-[0-9]{2}) 整体转化率 [0-9.]+%（[0-9]+ / [0-9]+）", line)
        if not match:
            break
        months.append(match[1])
    if not months:
        return ""
    return "整体转化率，月份为" + "、".join(months) + "。其余信息已省略，请重新取证。"


def _percent(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") + "%"


def _overall(month: str, values: dict) -> str:
    return (f"{month} 整体转化率 {_percent(values['rate_pct'])}"
            f"（{values['conversions']} / {values['visits']}）")


def _comparison(periods: dict, changes: dict | None) -> str:
    before, after = sorted(periods)
    first, last = periods[before], periods[after]
    lines = [_overall(before, first), _overall(after, last)]
    for group, earlier in first["groups"].items():
        later = last["groups"][group]
        label = " ".join(group.splitlines())
        lines.append(f"{label}转化率 {_percent(earlier['rate_pct'])} → {_percent(later['rate_pct'])}，"
                     f"流量占比 {_percent(earlier['weight_pct'])} → {_percent(later['weight_pct'])}。")
    if changes:
        lines.append(f"固定 {before} 的流量构成，{after} 的整体转化率为 {_percent(changes['fixed_pct'])}。")
        lines.append(f"组内贡献 {changes['within_pp']:+.2f} 个百分点，"
                     f"构成贡献 {changes['mix_pp']:+.2f} 个百分点，"
                     f"合计变化 {changes['total_pp']:+.2f} 个百分点。")
        if changes["reversal"]:
            trend = "提高" if changes["within_pp"] > 0 else "下降"
            overall = "下降" if changes["total_pp"] < 0 else "提高"
            lines.append(f"各组转化率均{trend}，但流量结构变化的影响更大，整体转化率反而{overall}。")
    lines.append("这些数据只能描述指标变化，不能单独证明渠道或投放原因。")
    return "\n".join(lines)


def verify_conversion(scope: dict, evidence: list[dict], gaps: set[str]) -> Review:
    """只选择目标范围内的证据。探索任务仅根据审查缺口增加调查深度。"""
    facts = findings(scope, evidence, gaps)
    if facts.mode == "overall":
        if facts.missing_months:
            return Review("missing_month", feedback=(
                "请用 calculate_conversion_rate 补查 " + "、".join(facts.missing_months) + " 的整体转化率。"))
        selected = {m: facts.rates[m] for m in facts.periods}
        return Review("overall", answer="\n".join(_overall(m, data) for m, data in selected.items()),
                      facts=(selected,), sources=(tuple(sorted(set(facts.rate_sources.values()))),))

    before, after = facts.periods
    if facts.groups is None:
        return Review("missing_groups", feedback=(
            f"请用 group_by_analysis 核对 {before} 至 {after} 的访客分组。"))
    if facts.split and facts.changes is None:
        return Review("missing_decomposition", feedback=(
            f"请用 decompose_metrics 分解 {before} 至 {after} 的组内和流量构成贡献。"))
    rows, sources = (facts.groups,), ((facts.group_index,),)
    if facts.split:
        rows += (facts.changes,)
        sources += ((facts.change_index,),)
    return Review("comparison", answer=_comparison(facts.groups["periods"], facts.changes if facts.split else None),
                  facts=rows, sources=sources)
