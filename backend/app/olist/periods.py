"""调查按用户指定月份比较，缺年份时在订单库中解析相对月份。"""

import re

from app.planner.periods import month_mentions
from app.tools.base import NeedsInput, ToolError


MONTH = r"^(?:[1-9][0-9]{3}-)?(?:0[1-9]|1[0-2])$"
_NUMBERS = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
_LAG = re.compile(r"(\d+|[零一二两三四五六七八九十百]+)个?月(?:以|之)?前")
_DATE = r"(?:\d{4}年)?(?:\d{1,2}|[一二三四五六七八九十]+)月|\d{4}-\d{2}"
# 方向词表：两套调查（月度 investigation 与两期 rate_task）共用同一份，避免各写一份。
UP_WORDS = "升高|上升|走高|变高|提高|增加|上涨|增长|攀升"
DOWN_WORDS = "降低|下降|走低|变低|减少|下跌|下滑|回落"

MONTH_COMPARISON = re.compile(
    rf"(?:比|较)(?:{_DATE}|上个?月|去年同期)(?:更|略|明显)?([高低])(?=了|一点|一些|得多|的原因|[，,。？！?!]|$)"
)
_COMPARISON = r"(?:同比|环比|去年同期|上年同期|(?:和|跟|比|与)?(?:上个?月|[\d零一二两三四五六七八九十百]+个?月前)(?:比|比较|相比|对比)?)"
_FIXED = re.compile(
    rf"(?:(?:以后|后续|今后|接下来)(?:都|统一|一直)?(?:固定)?(?:和|跟|与|比|用|以)|"
    rf"固定(?:比较)?(?:基准月?)?(?:为|用|是|跟|和|与)?)"
    rf"(?P<base>{_DATE})(?:比|比较|对比|作为基准月?|为基准月?)?"
)


def explicit_months(question: str) -> list[str]:
    # “比 2 月前”中的 2 是偏移量，不能同时用作 2 月。
    return month_mentions(_LAG.sub("", "".join(question.split())))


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


def month_distance(target: str, baseline: str) -> int:
    return (int(target[:4]) - int(baseline[:4])) * 12 + int(target[-2:]) - int(baseline[-2:])


def baseline_first(text: str, dates: list[re.Match]) -> bool:
    prefix = text[:dates[0].start()]
    middle = text[dates[0].end():dates[1].start()]
    fixed = _FIXED.search(text)
    return bool((fixed and fixed.start("base") == dates[0].start())
                or re.search(r"(?:相比于?|相较于?|相对于?|(?<!比)较|从|基准月为)$", prefix)
                or re.match(r"到|至|(?:作为|为)基准", middle)
                # 比较词位于两个日期之间时，逗号区分“甲相比乙”和“与乙相比，甲”。
                or re.match(r"(?:相比|相较)(?:[，,]|之下)", middle))


def rate_comparison(periods: list[str], question: str) -> dict:
    """自主调查允许反向比较，期次始终按计算角色排列。"""
    if len(periods) != 2 or periods[0] == periods[1] or not all(
            re.fullmatch(r"[1-9]\d{3}-(?:0[1-9]|1[0-2])", p) for p in periods):
        raise ToolError("必须指定两个不同的 YYYY-MM，先基准月再调查月。")
    base, target = periods
    lag = relative_months(question)
    if lag and earlier(target, lag) != base:
        raise ToolError(f"比较基准应为调查月之前 {lag} 个月，请核对同比或环比。")
    months = explicit_months(question)
    if len(months) > 2:
        raise ToolError("只支持比较两个自然月，请明确调查月和基准月。")
    if len(months) == 1 and not target.endswith(months[0]):
        raise ToolError("调查月与题面不一致。")
    if len(months) == 2:
        text = _LAG.sub("", "".join(question.split()))
        dates = list(re.finditer(_DATE, text))
        first, second = months
        if len(dates) == 2 and baseline_first(text, dates):
            first, second = second, first
        elif len(dates) != 2 or not (
                re.search("比|较|相对", text[dates[0].end():dates[1].start()])
                or re.match("相比|相较|比", text[dates[1].end():])):
            # 不带方向的枚举按时间先后比较，不能让模型任意调换方向。
            if base > target:
                raise ToolError("未指定比较方向时，请以较早月份为基准。")
            if target.endswith(second) and base.endswith(first):
                first, second = second, first
        if not target.endswith(first) or not base.endswith(second):
            raise ToolError("调查月或基准月与题面不一致，请按基准月、调查月的顺序重查。")
        if not lag and len(first) != len(second):
            if re.search(r"去年|上年|前年", text):
                years = 2 if "前年" in text else 1
                if int(target[:4]) - int(base[:4]) != years:
                    raise ToolError("基准年份与题面不符。")
            elif target[:4] != base[:4]:
                raise NeedsInput("跨年比较请写明两个年月，或指定同比、环比。")
    return {"baseline": base, "target": target, "lag": lag}


def specified_periods(question: str) -> list[str] | None:
    """只向规划器提供题面能独立确定的年月，不替它猜测缺失的年份。"""
    months = explicit_months(question)
    lag = relative_months(question)
    if len(months) == 1 and lag and len(months[0]) == 7:
        return [earlier(months[0], lag), months[0]]
    if len(months) != 2 or not all(len(m) == 7 for m in months):
        return None
    for pair in (months, months[::-1]):
        try:
            rate_comparison(pair, question)
        except ToolError:
            continue
        return pair
    raise NeedsInput("指定的两个年月与比较要求冲突，请确认调查月和基准月。")


def confirm_comparison(previous: dict, target: str, reason: str) -> None:
    pending = {**previous, "target": target}
    raise NeedsInput(f"{reason}。请为 {target} 指定基准，可回复“环比”“同比”“按上次间隔”或具体基准年月。",
                     resume_scope={"goal": previous, "pending_goal": pending})


def resolve_pending(question: str, previous: dict, pending: dict) -> dict | None:
    """澄清时孤立的月份是基准，保留本次待确认的目标月和分组。"""
    text = "".join(question.split()).strip("。？！?!")
    if re.fullmatch(r"(?:按|沿用)?(?:上次|之前|原来)(?:的)?(?:间隔|比较间隔)", text):
        lag = month_distance(previous["target"], previous["baseline"])
        if not 1 <= lag <= 99:
            raise NeedsInput("请直接写明基准年月。")
        text = f"比{lag}个月前"
    elif re.fullmatch(_DATE, text):
        text = f"跟{text}比"
    return follow_periods(text, explicit_months(text), pending)


def comparison_pair(question: str, mentions: list[str], target: str | None, baseline: str | None,
                    lag: int | None) -> tuple[str, str]:
    """检查月份角色，省略基准年份时取调查月之前最近一次出现的该月。"""
    if len(mentions) != 2 or not target or not baseline:
        raise NeedsInput("请明确一个调查月和一个比较基准月。")
    text = "".join(question.split())
    first, second = mentions
    dates = list(re.finditer(_DATE, text))
    if len(dates) == 2:
        middle = text[dates[0].end():dates[1].start()]
        if baseline_first(text, dates):
            first, second = second, first
        elif not re.search("比|较|相对", middle) and "比" not in text[dates[1].end():]:
            # 无明确语序时只允许唯一、可核对的角色分配。
            if target.endswith(second) and baseline.endswith(first):
                first, second = second, first
    if target[-2:] != first[-2:] or baseline[-2:] != second[-2:]:
        raise NeedsInput("模型识别的调查月与基准月不一致，请分别明确两个月份。")
    if re.search("去年|上年|前年|今年", text) and not lag:
        if ("-" in first and "-" not in second and first == mentions[0] and
                len(dates) == 2 and re.search("(?:去年|上年|前年)$", middle)):
            years = 2 if middle.endswith("前年") else 1
            second = f"{int(first[:4]) - years:04d}-{second}"
        else:
            raise NeedsInput("请明确两个比较月份的年份。")
    if "-" in first and "-" not in second:
        if first[-2:] == second and lag is None:
            raise NeedsInput("两个月份相同，请明确基准年份或说明是否同比。")
        distance = (int(first[-2:]) - int(second)) % 12 or 12
        second = earlier(first, distance)
    if "-" in second and "-" not in first:
        raise NeedsInput("只指定了基准年份，请补充调查年份。")
    if first == second or ("-" in first and first < second):
        raise NeedsInput("请提供早于调查月的比较基准。")
    if lag and (earlier(first, lag) != second if "-" in first else
                ((int(first) - int(second)) % 12 or 12) != lag):
        raise NeedsInput("指定月份和相对时间不一致，请明确基准月。")
    return first, second


def follow_periods(question: str, mentions: list[str], previous: dict) -> dict | None:
    """只继承明确的时间追问。指标、筛选或粒度变化交回常规规划。"""
    text = "".join(question.split()).strip("，。？！?!、")
    text = re.sub(r"^(?:那么|那|再|继续|请|帮我|换成|改成|改为|换到|看下|看看|看|调查|对比|用|如果是|如果|，)+", "", text)
    text = re.sub(r"(?:呢|如何|怎么样|的情况|试试|吧|，)+$", "", text)
    target, baseline, lag = previous["target"], previous["baseline"], previous["lag"]
    fixed = previous.get("fixed_baseline", False)
    target_only = False
    if _FIXED.fullmatch(text) and len(mentions) == 1:
        baseline, lag, fixed = mentions[0], None, True
        if len(baseline) == 2:
            distance = (int(target[-2:]) - int(baseline)) % 12
            if not distance:
                raise NeedsInput("固定基准与调查月同月，请写明基准年份。")
            baseline = earlier(target, distance)
    elif text in {"上月", "上个月", "前一个月"}:
        target = earlier(target, 1)
        target_only = True
    elif re.fullmatch(rf"(?:按)?{_COMPARISON}", text):
        lag = relative_months(text)
        if not lag:
            return None
    elif len(mentions) == 1:
        month = mentions[0]
        value = month if "-" in month else f"{target[:4]}-{month}"
        if re.fullmatch(_DATE, text):
            target = value
            target_only = True
        elif re.fullmatch(rf"(?:{_DATE})[，,]?{_COMPARISON}", text):
            target, lag = value, relative_months(text)
        elif re.fullmatch(rf"(?:和|跟|比|与|基准月改为|基准换成)(?:{_DATE})(?:比|比较|相比|对比)?", text):
            baseline, lag, fixed = month, None, False
        else:
            return None
    elif len(mentions) == 2 and re.fullmatch(rf"(?:{_DATE})(?:比|与|和|跟)(?:{_DATE})(?:比|相比|对比)?", text):
        a, baseline = mentions
        target, lag, fixed = (a if "-" in a else f"{target[:4]}-{a}"), None, False
    else:
        return None
    if lag:
        baseline, fixed = earlier(target, lag), False
    elif target_only and target != previous["target"] and not fixed:
        confirm_comparison(previous, target, f"上次只指定了 {previous['target']} 与 {baseline}，未指定后续沿用方式")
    if len(baseline) == 7 and target <= baseline:
        kind = "固定基准月" if fixed else "基准月"
        confirm_comparison(previous, target, f"{kind} {baseline} 必须早于调查月")
    if target == baseline or (len(baseline) == 2 and target.endswith(baseline) and not lag):
        raise NeedsInput("调查月与基准月相同，请明确另一个月份。")
    return {**previous, "target": target, "baseline": baseline, "lag": lag, "fixed_baseline": fixed}


def resolve_periods(question: str, mentions: list[str], target: str | None,
                    baseline: str | None) -> dict:
    lag = relative_months(question)
    fixed = _FIXED.search("".join(question.split()))
    if fixed and (lag or len(mentions) != 2):
        raise NeedsInput("请分别指定一个调查月和固定基准月，不要同时使用相对时间。")
    if not mentions:
        raise NeedsInput("请明确调查的目标月份，例如 2018 年 8 月。")
    if len(mentions) == 1:
        target = mentions[0]
        if not lag and re.search("去年|前年|今年|上年|往年|同期", question):
            raise NeedsInput("请写明调查和比较的年月，避免混淆年份。")
        baseline = earlier(target, lag) if lag and "-" in target else None
        lag = lag or 1
    else:
        target, baseline = comparison_pair(question, mentions, target, baseline, lag)
    if not target or baseline == target:
        raise NeedsInput("请明确调查的月份和比较基准，例如 2018 年 8 月比 7 月。")
    if fixed and not baseline.endswith(explicit_months(fixed["base"])[0]):
        raise NeedsInput("固定基准月与比较月份不一致，请明确两个年月。")
    return {"target": target, "baseline": baseline, "lag": lag, "fixed_baseline": bool(fixed)}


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
    # 固定年月不读目标表，避免无列读取触发只读执行器的表权限检查。
    source = "" if base and "-" in base else " FROM target"
    return f"""WITH target AS (SELECT {new} AS m),
    periods AS (SELECT 0 AS seq, {old} AS month{source} UNION ALL SELECT 1, m FROM target)"""
