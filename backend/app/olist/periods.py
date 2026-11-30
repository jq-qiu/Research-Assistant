"""调查按用户指定月份比较，缺年份时在订单库中解析相对月份。"""

import re

from app.tools.base import NeedsInput


MONTH = r"^(?:[1-9][0-9]{3}-)?(?:0[1-9]|1[0-2])$"
_NUMBERS = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
_LAG = re.compile(r"(\d+|[零一二两三四五六七八九十百]+)个?月(?:以|之)?前")


def relative_months(question: str) -> int | None:
    text = "".join(question.split())
    offsets = set()
    if re.search("上个?月|环比", text):
        offsets.add(1)
    if re.search("同比|去年同期|上年同期", text):
        offsets.add(12)
    for number in _LAG.findall(text):
        number = number.replace("两", "二")
        if number in _NUMBERS:
            offsets.add(_NUMBERS.index(number) + 1)
        elif number.isdecimal() and len(number) <= 2 and 1 <= int(number) <= 99:
            offsets.add(int(number))
        else:
            raise NeedsInput("请用具体年月说明比较基准。")
    if len(offsets) > 1:
        raise NeedsInput("检测到多个比较基准，请一次选择一个基准月。")
    return next(iter(offsets), None)


def earlier(month: str, lag: int) -> str:
    year, number = map(int, month.split("-"))
    year, index = divmod(year * 12 + number - 1 - lag, 12)
    return f"{year:04d}-{index + 1:02d}"


def resolve_periods(question: str, mentions: list[str], target: str | None,
                    baseline: str | None) -> dict:
    lag = relative_months(question)
    if len(mentions) == 1:
        target = mentions[0]
        if not lag and re.search("去年|前年|今年|上年|往年|同期", question):
            raise NeedsInput("请写明调查和比较的年月，避免混淆年份。")
        baseline = earlier(target, lag) if lag and "-" in target else None
        lag = lag or 1
    elif mentions:
        if (len(mentions) != 2 or not target or not baseline or
                not any(target.endswith(a) and baseline.endswith(b)
                        for a, b in (mentions, mentions[::-1]))):
            raise NeedsInput("模型识别的比较月份与问题不一致，请明确调查月与基准月。")
        if lag and ("-" not in target or not earlier(target, lag).endswith(baseline)):
            raise NeedsInput("指定月份和相对时间不一致，请明确基准月。")
    if not target or baseline == target:
        raise NeedsInput("请明确调查的月份和比较基准，例如 2018 年 8 月比 7 月。")
    return {"target": target, "baseline": baseline, "lag": lag}


def periods_sql(scope: dict) -> str:
    target, base = scope["target"], scope["baseline"]
    new = f"'{target}'"
    if len(target) == 2:
        new = f"""(SELECT MAX(substr(order_purchase_timestamp,1,7)) FROM orders
                   WHERE order_status='delivered' AND substr(order_purchase_timestamp,6,2)='{target}')"""
    if not base:
        old = f"strftime('%Y-%m', m||'-01','-{scope.get('lag') or 1} month')"
    elif len(base) == 2:
        old = f"(CAST(substr(m,1,4) AS INTEGER)-('{base}'>=substr(m,6,2)))||'-{base}'"
    else:
        old = f"'{base}'"
    return f"""WITH target AS (SELECT {new} AS m),
    periods AS (SELECT 0 AS seq, {old} AS month FROM target UNION ALL SELECT 1, m FROM target)"""
