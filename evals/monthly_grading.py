"""独立核对 Olist 月度报告。只接收评测参考行和运行结果，不调用线上报告渲染器。"""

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
    if corrections != ([] if confirmed else [f"未出现预期的{expected},停止追查。"]):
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


def check_sources(lines, evidence, totals):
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
            groups = rows
    # 假设核验会再次引用之前的计算。其余引用必须一一对应汇总、分组或独立复查。
    primary = ["1", "1"] if len(totals[0]) == 5 else ["1"]
    main_refs = [ref for line in lines if "—" not in line for ref in REFERENCE.findall(line)]
    if sorted(main_refs) != sorted(primary + [str(i) for i in range(2, len(evidence) + 1)]):
        return "报告含重复引用或额外断言"
    return ""


def report_error(result, mode, expected, *, direction=None, days=None):
    """以独立参考行核对汇总证据，再按字段核对交付文字和下钻引用。"""
    if not result.evidence or result.evidence[0].get("data", {}).get("rows") != expected:
        return "两期原始统计或月份与参考值不符"
    lines = [normalize(line) for line in result.answer.splitlines() if line.strip()]
    if len(lines) < 2:
        return "报告缺少两期比较或统计明细"
    old, new = expected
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
    return check_sources(lines, result.evidence, expected)
