"""独立核对 Olist 月度报告。只接收评测参考行和运行结果，不调用线上报告渲染器。"""

from calendar import monthrange
from fractions import Fraction
import re


METRICS = {
    "late": r"(?:物流延迟率|订单晚到率|延迟率|晚到率)",
    "retention": r"(?:次月留存率|次月留存)",
    "bad_review": r"(?:差评订单率|差评率)",
}
UP = r"(?:上升|升高|提高|增加|增长|上涨)"
DOWN = r"(?:下降|下滑|降低|减少|下跌)"
ARROW = r"(?:→|->|至|到)"
REFERENCE = re.compile(r"\[([0-9]+)\]")

# 从公开快照逐笔读取订单、商品行和评分，按日截取后独立统计，不使用调查器的汇总查询。
# 每行依次为原表天数、样本天数、最后下单日、两个窗口各自的样本数及金额分或命中数。
WINDOWS = {
    ("decline", "2018-07", "2018-08"): [[31, 31, 31, 5568, 78554248, 5386, 75608887],
                                       [31, 29, 29, 6351, 83857664, 6340, 83703060]],
    ("decline", "2018-05", "2018-06"): [[31, 31, 31, 6617, 95316341, 6479, 93416861],
                                       [30, 30, 30, 6099, 85607786, 5976, 84076798]],
    ("decline", "2017-07", "2017-08"): [[31, 31, 31, 3872, 48160452, 3729, 46462833],
                                       [31, 31, 31, 4193, 55469970, 4050, 53479144]],
    ("decline", "2018-05", "2018-07"): [[31, 31, 31, 6749, 97754469, 6617, 95316341],
                                       [31, 31, 31, 6159, 86795346, 5846, 82314944]],
    ("decline", "2018-04", "2018-06"): [[30, 30, 30, 6798, 97353409, 6563, 93833045],
                                       [30, 30, 30, 6099, 85607786, 5976, 84076798]],
    ("decline", "2018-03", "2018-05"): [[31, 31, 31, 7003, 95335625, 6839, 92896942],
                                       [31, 31, 31, 6749, 97754469, 6617, 95316341]],
    ("late", "2018-07", "2018-08"): [[31, 31, 31, 5565, 162, 5383, 155],
                                     [31, 29, 29, 6351, 393, 6340, 393]],
    ("late", "2018-05", "2018-06"): [[31, 31, 31, 6617, 442, 6479, 442],
                                     [30, 30, 30, 6096, 71, 5973, 71]],
    ("bad_review", "2018-03", "2018-04"): [[31, 31, 31, 6784, 1437, 6623, 1408],
                                           [30, 30, 30, 6752, 797, 6519, 775]],
}


def normalize(text: str) -> str:
    text = re.sub(r"\s+", "", text).translate(str.maketrans("（），％−", "(),%-"))
    text = re.sub(r"([0-9]{4})年([0-9]{1,2})月", lambda m: f"{m[1]}-{int(m[2]):02d}", text)
    return re.sub(r"(?<![\d,])\d{1,3}(?:,\d{3})+(?!\d)", lambda m: m[0].replace(",", ""), text)


def percent(ratio: Fraction) -> str:
    """按原始分数分别舍入到 2 至 4 位，不允许用已显示的百分数相减。"""
    choices = {f"{100 * ratio:.{places}f}" for places in (2, 3, 4)}
    choices.update(x.rstrip("0").rstrip(".") for x in tuple(choices))
    return "(?:" + "|".join(map(re.escape, sorted(choices))) + ")"


def money(cents: int) -> str:
    return re.escape(f"{Fraction(cents, 100):.2f}")


def amount(cents: int) -> str:
    return (r"\+" if cents > 0 else "") + money(cents)


def points(ratio: Fraction) -> str:
    return (r"\+" if ratio >= 0 else "-") + percent(abs(ratio)) + "个?百分点"


def change_words(delta: Fraction | int) -> str:
    if delta == 0:
        return "持平"
    return UP if delta > 0 else DOWN


def check_rate(lines, mode, old, new, direction, days):
    before = Fraction(old[2], old[1])
    after = Fraction(new[2], new[1])
    delta = after - before
    metric = rf"{days}天复购率" if mode == "repurchase" else METRICS[mode]
    sign = r"\+" if delta >= 0 else "-"
    trend = rf"(?:变化{sign}|{change_words(delta)}{sign}?)"
    if not re.fullmatch(rf"{metric}{trend}{percent(abs(delta))}个?百分点。?\[1\]", lines[0]):
        return "报告指标、涨跌方向、百分点变化或汇总引用不符"

    def sample(row, ratio):
        return rf"{row[2]}/{row[1]}\({percent(ratio)}%\)"

    if not re.fullmatch(rf"{sample(old, before)}{ARROW}{sample(new, after)}。?", lines[1]):
        return "报告两期分子、分母或百分比不符"
    if any("%" in line and not line.startswith("剔除同向贡献最大的组") for line in lines[2:]):
        return "报告含额外的百分比断言"
    corrections = [line for line in lines if "未出现预期" in line]
    expected = "上升" if direction == "up" else "下降"
    confirmed = delta > 0 if direction == "up" else delta < 0
    if corrections != ([] if confirmed or direction is None else [f"未出现预期的{expected},停止追查。"]):
        return "报告未正确处理用户的涨跌前提"
    return ""


def check_sales(lines, old, new):
    delta = new[3] - old[3]
    if delta > 0:
        summary = rf"{UP}{money(delta)},未出现销售额下降,停止追查降幅。"
    elif delta == 0:
        summary = "销售额持平,未出现销售额下降,停止追查降幅。"
    else:
        if new[1] >= old[1]:
            cause = "订单量未减少,降幅来自客单价下降"
        elif new[3] * old[1] >= old[3] * new[1]:
            cause = "客单价未下降,降幅来自订单减少"
        else:
            cause = "订单量和客单价均下降"
        summary = rf"{DOWN}{money(-delta)}。{cause}。"
    if not re.fullmatch(rf"{summary}\[1\]", lines[0]):
        return "报告商品额方向、差额、订单与客单价结论或汇总引用不符"
    if not re.fullmatch(r"全站已签收订单,按下单月计算商品额,不含运费,单位为(?:巴西)?雷亚尔。", lines[1]):
        return "报告商品额范围或货币单位不符"
    totals = rf"(?:商品额|商品销售额){money(old[3])}{ARROW}{money(new[3])},订单{old[1]}{ARROW}{new[1]}单。"
    averages = [money(round(Fraction(row[3], row[1]))) for row in (old, new)]
    if lines.count("订单量与客单价[1]") != 1:
        return "报告缺少唯一的订单量与客单价引用"
    pos = lines.index("订单量与客单价[1]") + 1
    if (len(lines) <= pos + 1 or not re.fullmatch(totals, lines[pos])
            or not re.fullmatch(rf"客单价{averages[0]}{ARROW}{averages[1]}。", lines[pos + 1])):
        return "报告商品额、订单数或客单价不符"
    # 用未舍入的基期单价和订单数差额核对贡献，不从报告中的两位小数倒推。
    volume = round(Fraction(old[3], old[1]) * (new[1] - old[1]))
    impact = (rf"先固定基期客单价,订单量贡献{amount(volume)},"
              rf"客单价贡献{amount(delta - volume)},合计{amount(delta)}。")
    if len(lines) <= pos + 2 or not re.fullmatch(impact, lines[pos + 2]):
        return "报告订单量、客单价贡献或合计不符"
    return ""


def check_rate_groups(lines, pos, groups, totals):
    """用目标期命中数减去按原组内率推算的命中数，独立估算组内贡献。"""
    old, new = totals
    if (any(len(row) != 5 or not isinstance(row[0], str)
            or not all(type(x) is int for x in row[1:]) for row in groups)
            or len({r[0] for r in groups}) != len(groups)
            or any(not (0 <= a <= n and 0 <= b <= k) for _, n, a, k, b in groups)
            or [sum(col) for col in zip(*(row[1:] for row in groups), strict=True)] != [*old[1:3], *new[1:3]]):
        return "分组样本与汇总证据不符"
    delta = Fraction(new[2], new[1]) - Fraction(old[2], old[1])
    within = sum((b - Fraction(k * a, n)) / new[1] for _, n, a, k, b in groups if n)
    impact = rf"样本构成变化贡献{points(delta - within)},组内比率变化贡献{points(within)}。"
    if pos >= len(lines) or not re.fullmatch(impact, lines[pos]):
        return "报告样本构成或组内比率贡献不符"
    # 直接用两期组内命中数占全站样本的份额之差复核各组，不复用线上分解器。
    net = {label: Fraction(b, new[1]) - Fraction(a, old[1]) for label, _, a, _, b in groups}
    top = sorted((key for key in net if net[key] * delta > 0), key=lambda key: -abs(net[key]))[:3]
    for offset, key in enumerate(top, 1):
        pattern = rf"{re.escape(normalize(key))}合计贡献{points(net[key])}。"
        if pos + offset >= len(lines) or not re.fullmatch(pattern, lines[pos + offset]):
            return "报告重点分组、排序或贡献值不符"
    return ""


def check_probe(lines, index, rows, totals, groups):
    """用上一维度的原始分组独立扣减，不从报告中猜测剔除对象。"""
    old, new = totals
    change = Fraction(new[2], new[1]) - Fraction(old[2], old[1])
    if not groups or any(len(row) != 5 for row in groups):
        return "复查缺少对应的分组证据"
    label, n, a, k, b = max(groups, key=lambda g: change * (g[4] * old[1] - g[2] * new[1]))
    expected = [[old[0], old[1] - n, old[2] - a, 1], [new[0], new[1] - k, new[2] - b, 1]]
    if rows != expected or min(row[1] for row in expected) <= 0:
        return "剔除重点组后的查询与原始分组不符"
    first, last = [Fraction(r[2], r[1]) for r in rows]
    trend = "持平" if first == last else "趋势仍成立" if (last - first) * change > 0 else "趋势反转"
    statement = (rf"剔除同向贡献最大的组{re.escape(normalize(label))}后,{percent(first)}%{ARROW}"
                 rf"{percent(last)}%,{trend}。剩余命中数/样本数为"
                 rf"{rows[0][2]}/{rows[0][1]}{ARROW}{rows[1][2]}/{rows[1][1]}。\[{index}\]")
    if not any(re.fullmatch(statement, line) for line in lines):
        return "报告剔除对象、复查比率、剩余样本或趋势不符"
    return ""


def check_sources(lines, evidence, totals, mode):
    cited = [index for line in lines for index in REFERENCE.findall(line)]
    if set(cited) != {str(i) for i in range(1, len(evidence) + 1)}:
        return "报告存在遗漏或越界引用"
    if any(len(REFERENCE.findall(line)) > 1 for line in lines):
        return "报告把多个查询编号堆在同一条结论中"
    groups = None
    for i, item in enumerate(evidence[1:], 2):
        title = normalize(item.get("summary", ""))
        rows = item.get("data", {}).get("rows")
        if not title or not rows or not all(isinstance(row, list) and row for row in rows):
            return f"证据 [{i}] 缺少查询标题或结果"
        if title == "剔除重点组复查趋势":
            if error := check_probe(lines, i, rows, totals, groups):
                return error
        else:
            if title == "验证重点品类的销量和件均金额":
                title = "重点品类" + normalize(rows[0][0])
            if lines.count(f"{title}[{i}]") != 1:
                return f"报告分组与引用 [{i}] 不匹配"
            if mode != "decline":
                pos = lines.index(f"{title}[{i}]") + 1
                if error := check_rate_groups(lines, pos, rows, totals):
                    return f"证据 [{i}] {error}"
            groups = rows
    # 假设核验会再次引用之前的计算。其余引用必须一一对应汇总、分组或独立复查。
    primary = ["1", "1"] if mode == "decline" else ["1"]
    main_refs = [ref for line in lines if "—" not in line for ref in REFERENCE.findall(line)]
    if sorted(main_refs) != sorted(primary + [str(i) for i in range(2, len(evidence) + 1)]):
        return "报告含重复引用或额外断言"
    return ""


def check_windows(lines, mode, expected, windows, evidence):
    """从独立参考行复算窗口报告。返回是否应暂停归因，以及评分错误。"""
    limits = [monthrange(*map(int, row[0].split("-")))[1] for row in expected]
    if all(w[1] == end for w, end in zip(windows, limits, strict=True)):
        return False, ""
    dates = "".join(f"{r[0]}原表{w[0]}/{end}天,入选{w[1]}天,最后下单日为{w[2]}日。"
                    for r, w, end in zip(expected, windows, limits, strict=True))
    if dates not in lines or (any(w[0] > w[1] for w in windows)
                              and not any("不能据此断定数据丢失" in line for line in lines)):
        return False, "未正确区分下单日和入选样本的覆盖"

    old, new = expected
    sales = mode == "decline"
    delta = new[3] - old[3] if sales else Fraction(new[2], new[1]) - Fraction(old[2], old[1])
    end = min(w[2] for w in windows)
    actual = [line for line in lines if line.startswith("两月均取")]
    checks = []
    changed = False
    for day, pos in ((end, 3), (end-1, 5)):
        (n, a), (k, b) = (w[pos:pos+2] for w in windows)
        label = f"两月均取1–{day}日,"
        if sales:
            diff = b - a
            pct = rf"\+{percent(Fraction(diff, a))}" if diff >= 0 else "-" + percent(Fraction(-diff, a))
            checks.append(label + rf"商品额{money(a)}{ARROW}{money(b)}雷亚尔\({pct}%\)。")
        else:
            diff = Fraction(b, k) - Fraction(a, n)
            checks.append(label + rf"命中数/样本数为{a}/{n}{ARROW}{b}/{k},比率{change_words(diff)}。")
        changed |= change_words(diff) != change_words(delta)
    if len(actual) != 2 or not all(re.fullmatch(rule, line) for rule, line in zip(checks, actual, strict=False)):
        return False, "同期复算的日期、数值或方向错误"
    if not changed:
        return False, "窗口方向一致却停止调查" if any("暂停整月归因" in line for line in lines) else ""
    if (len(evidence) != 1 or REFERENCE.findall("".join(lines)) != ["1"]
            or not any("涨跌方向随比较窗口改变,暂停整月归因" in line for line in lines)
            or any(re.search("贡献|降幅来自|假设核验|原因是|导致", line) for line in lines)):
        return True, "未明确说明反转或仍在归因"
    if not sales:
        prefix = re.match(rf"{new[0]}(?:比|较|相比){old[0]},?", lines[0])
        if not prefix:
            return True, "报告目标月或基准月不符"
        return True, check_rate([lines[0][prefix.end():], *lines[1:]], mode, old, new, None, None)
    sign = r"\+" if delta >= 0 else "-"
    header = (rf"按库内现有记录,{new[0]}比{old[0]}{change_words(delta)}{money(abs(delta))}"
              rf"\({sign}{percent(Fraction(abs(delta), old[3]))}%\)。\[1\]")
    amounts = rf"商品额{money(old[3])}{ARROW}{money(new[3])},订单{old[1]}{ARROW}{new[1]}单。"
    if (not re.fullmatch(header, lines[0])
            or lines[1] != "全站已签收订单,按下单月计算商品额,不含运费,单位为巴西雷亚尔。"
            or sum(bool(re.fullmatch(amounts, line)) for line in lines) != 1):
        return True, "原始销售额比较、口径或引用错误"
    return True, ""


def report_error(result, mode, expected, *, direction=None, days=None):
    """以独立参考行核对汇总证据，再按字段核对交付文字和下钻引用。"""
    if len(expected) != 2 or not result.evidence:
        return "缺少两期汇总证据"
    old, new = expected
    key = (mode, old[0], new[0])
    rows = expected
    if mode in {"decline", "late", "bad_review"}:
        if key not in WINDOWS:
            return "缺少独立窗口参考统计"
        rows = [r + w for r, w in zip(expected, WINDOWS[key], strict=True)]
    if result.evidence[0].get("data", {}).get("rows") != rows:
        return "两期原始统计或月份与参考值不符"
    lines = [normalize(line) for line in result.answer.splitlines() if line.strip()]
    if len(lines) < 2:
        return "报告缺少两期比较或统计明细"
    if key in WINDOWS:
        stopped, error = check_windows(lines, mode, expected, WINDOWS[key], result.evidence)
        if error or stopped:
            return error
    prefix = re.match(rf"{new[0]}(?:比|较|相比){old[0]},?", lines[0])
    if not prefix:
        return "报告目标月或基准月不符"
    lines[0] = lines[0][prefix.end():]
    if any(re.search(r"\d{4}-\d{2}(?:比|较|相比)|(?:销售额|商品额|延迟率|晚到率|留存率|复购率|差评率)"
                     rf"(?:从|由|变化|{UP}|{DOWN})", line) for line in lines[2:]):
        return "报告含重复的月度结论"
    if mode == "decline":
        error = check_sales(lines, old, new)
    else:
        error = check_rate(lines, mode, old, new, direction, days)
    if error:
        return error
    return check_sources(lines, result.evidence, expected, mode)
