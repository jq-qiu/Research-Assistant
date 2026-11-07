"""校验转化率任务的证据覆盖范围，由结构化字段生成可核对的分析结论。"""

import re

from .registry import Review


_CHINESE_MONTHS = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
_MONTH = re.compile(
    r"(?<!\d)(?:(\d{4})-(0[1-9]|1[0-2])(?!\d)|"
    r"(?:(\d{4})年)?(0?[1-9]|1[0-2]|十[一二]?|[一二三四五六七八九])月)"
)


def _requested_months(question: str) -> set[str]:
    """提取明确出现的年月或月份。相对时间仍由模型根据上下文解析。"""
    months = set()
    for match in _MONTH.finditer("".join(question.split())):
        iso_year, iso_month, year, month = match.groups()
        if iso_year:
            months.add(f"{iso_year}-{iso_month}")
            continue
        number = int(month) if month.isdigit() else _CHINESE_MONTHS.index(month) + 1
        months.add((year or "") + f"-{number:02d}")
    return months


def _covers(periods: dict, requested: set[str]) -> bool:
    return all(any(month.endswith(target) for month in periods) for target in requested)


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


def verify_conversion(question: str, evidence: list[dict]) -> Review:
    requested = _requested_months(question)
    intent = re.sub(r"(?:不必|不用|无需|不要)(?:分析|做|查|看)?(?:原因|归因|分组|分解)", "", question)
    split = bool(re.search(r"贡献|分解|量化", intent))
    attribution = split or bool(re.search(r"为什么|为啥|为何|原因|归因|导致|变差|怎么回事", intent))
    grouped = attribution or bool(re.search(r"分组|各组|[新老]访客|人群", intent))
    rates = {}
    groups = {}
    changes = {}
    for item in evidence:
        data = item["data"]
        if item["name"] == "calculate_conversion_rate":
            rates.update(data)
        elif item["name"] == "group_by_analysis":
            periods = data["periods"]
            if _covers(periods, requested):
                groups[tuple(sorted(periods))] = data
        elif item["name"] == "decompose_metrics":
            changes[data["baseline_month"], data["comparison_month"]] = data

    # 语义审查可能要求补查分组，即便原问题没有命中归因关键词。
    if grouped or groups or (not rates and changes):
        if not groups:
            return Review("missing_groups", feedback="缺少指定月份的分组对比，请用 group_by_analysis 核对两期数据。")
        pair = next(reversed(groups))
        period_data = groups[pair]
        decomposition = changes.get(pair)
        if (split or (attribution and period_data["reversal"])) and not decomposition:
            return Review("missing_decomposition", feedback=(
                f"请用 decompose_metrics 分解 {pair[0]} 至 {pair[1]} 的组内和流量构成贡献。"))
        facts = (period_data, decomposition) if decomposition else (period_data,)
        return Review("comparison", answer=_comparison(period_data["periods"], decomposition), facts=facts)

    if not rates or not _covers(rates, requested):
        return Review("missing_month", feedback="请用 calculate_conversion_rate 查询问题指定的月份。")
    selected = [m for m in sorted(rates) if not requested or any(m.endswith(t) for t in requested)]
    return Review("overall", answer="\n".join(_overall(m, rates[m]) for m in selected),
                  facts=({m: rates[m] for m in selected},))
