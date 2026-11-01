"""用表内年月核对模型选择的时间范围，区分枚举、连续区间和排除项。"""

import re

from app.tools.base import NeedsInput


_NUMBERS = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
_PART = r"(?:1[0-2]|0?[1-9]|十[一二]?|[一二三四五六七八九])"
_SPAN = r"(?:到|至|~|～|—)"
_DATE = re.compile(
    rf"(?<!\d)(?:(\d{{4}})-(0[1-9]|1[0-2])(?!\d)|(?:(\d{{4}})年)?"
    rf"((?:{_PART}[、,，和及])*(?:{_PART}))(?:月|(?={_SPAN})))"
)
_EXCLUDE = re.compile(r"(?:排除|除去?|去掉|剔除|不含|不包括|(?:不|不用|不要|无需|不需要)(?:查询|查看|查|看|统计))$")
_ALL = re.compile(r"(所有|全部|每个|各个|每一|各)月份?")


def month_mentions(question: str) -> list[str]:
    """只提取明示的月或年月，年份缺省时由业务模块决定是否允许推断。"""
    labels = []
    for match in _DATE.finditer("".join(question.split())):
        iso_year, iso_month, year, parts = match.groups("")
        if iso_year:
            labels.append(f"{iso_year}-{iso_month}")
            continue
        for part in re.split("[、,，和及]", parts):
            number = int(part) if part.isdigit() else _NUMBERS.index(part) + 1
            labels.append(f"{year}-{number:02d}" if year else f"{number:02d}")
    return labels


def _months(match: re.Match, available: tuple[str, ...]) -> list[str]:
    iso_year, iso_month, year, parts = match.groups("")
    if iso_year:
        return [f"{iso_year}-{iso_month}"]
    result = []
    for part in re.split("[、,，和及]", parts):
        number = int(part) if part.isdigit() else _NUMBERS.index(part) + 1
        matches = [m for m in available if m.endswith(f"{year}-{number:02d}")]
        if len(matches) != 1:
            raise NeedsInput("请确认年份和月份，所选月份不存在或跨年重名。")
        result.append(matches[0])
    return result


def _between(left: str, right: str, available: tuple[str, ...]) -> set[str]:
    """逐个检查月份，避免直接切片忽略表中缺月。"""
    current, end = sorted((left, right))
    periods = set()
    while current <= end:
        if current not in available:
            raise NeedsInput(f"指定区间缺少 {current}，请补充数据或缩小范围。")
        periods.add(current)
        if current == end:
            break
        year, month = map(int, current.split("-"))
        current = f"{year + month // 12:04d}-{month % 12 + 1:02d}"
    return periods


def resolve_months(question: str, proposed: list[str] | str, available: tuple[str, ...],
                   *, overall: bool, prior: set[str], action: str) -> list[str]:
    text = "".join(question.split())
    included, excluded, interior = set(), set(), set()
    previous = None
    end = 0
    negative = False
    for match in _DATE.finditer(text):
        prefix = text[end:match.start()]
        months = _months(match, available)
        span = previous and re.fullmatch(_SPAN, prefix)
        if not span:
            negative = bool(_EXCLUDE.search(prefix))
        elif overall:
            interval = _between(previous, months[0], available)
            if negative:
                excluded.update(interval)
            else:
                interior.update(interval - {previous, months[0]})
        (excluded if negative else included).update(months)
        end, previous = match.end(), months[-1]

    # 未限定区间的“所有月份”以表为准，区间中的“每月”仅指该区间。
    if proposed == "all" or (_ALL.search(text) and not included):
        chosen = set(available) - excluded
    else:
        chosen = set(proposed)
        if len(chosen) != len(proposed) or chosen & excluded:
            raise NeedsInput("规划包含重复或已排除的月份，请确认查询范围。")
    required = (included | interior) - excluded
    if action == "add":
        if not prior or not prior < chosen:
            raise NeedsInput("追加月份时须保留原目标并包含新月份，请确认完整范围。")
        if required:
            required.update(prior)
    elif action == "remove":
        removed = excluded or included
        if not prior or not chosen < prior or (removed and chosen != prior - removed):
            raise NeedsInput("移除月份后的范围与原目标不一致，请确认保留的月份。")
        required = chosen
    elif action == "keep" and chosen != prior:
        raise NeedsInput("当前月份与原目标不一致，请确认是否需要修改月份。")
    if included <= chosen and overall:
        chosen.update(interior - excluded)
    if not chosen or not chosen <= set(available):
        raise NeedsInput("目标月份不在数据范围内，请重新确认。")
    if not required <= chosen or (overall and required and chosen != required):
        raise NeedsInput("计划与问题中的月份不一致，请确认需要查询的月份。")
    return sorted(chosen)
