"""从合成数据的原始计数重算报告断言，不依赖应用的归因计算或报告生成器。"""

from fractions import Fraction
import re

from adaptive_cases import CELLS, expected
from monthly_grading import normalize, percent, points


FIELDS = ("期次", "样本数", "命中数", "剔除组")
# 业务标签独立于模型参数。自选维度也必须与该维度的原始计数对应。
METRICS = {
    "locker": r"(?:入柜月)?(?:超时包裹占比|包裹超时率|超时率)(?:\(停留(?:严格超过|超过|>)48小时\))?",
    "printing": r"(?:完工月)?(?:返工工单占比|工单返工率|返工率)",
}
AXES = {"locker": {1: "仓库", 2: "场地"}, "printing": {1: "印刷类型", 2: "班次"}}


def rate(row):
    return Fraction(row[2], row[1])


def reference_groups(case, months):
    for axis in case.axes:
        groups = {}
        for month, first, second, count, hits in CELLS[case.db]:
            label = (first, second)[axis-1]
            row = groups.setdefault(label, [0] * 4)
            offset = 2 * months.index(month)
            row[offset] += count
            row[offset+1] += hits
        yield AXES[case.db][axis], groups


def factor_patterns(case, sample, index, item, rows):
    args = item["arguments"]
    groups = {label: counts for label, *counts in item["data"]["rows"]}
    months = [row[0] for row in rows]
    label = normalize(sample["axes"][{"a": 0, "b": 1}[args["axis"]]])
    if len(groups) != len(item["data"]["rows"]) or (label, groups) not in reference_groups(case, months):
        raise ValueError("分组数据不符")
    old, new = rows
    delta = rate(new) - rate(old)
    # 用本期构成和基期组内比率求中间值，避免从已舍入的百分数相减。
    intermediate = sum(Fraction(k, new[1])*Fraction(a, n) for n, a, k, _ in groups.values())
    mix, within = intermediate - rate(old), rate(new) - intermediate
    contributions = {label: Fraction(b, new[1])-Fraction(a, old[1]) for label, (_, a, _, b) in groups.items()}
    driver = max(contributions, key=lambda label: case.direction*contributions[label])
    kind, effect = {"mix": ("样本构成", mix), "within": ("组内比率", within)}[args["hypothesis"]]
    verdict = "没有贡献" if not effect else "与总变化同向" if effect*delta > 0 else "方向相反"
    return driver, [
        rf"按{re.escape(label)}检验{kind}变化,结果为{verdict}。\[{index}\]",
        rf"样本构成贡献{points(mix)},组内变化贡献{points(within)}。",
        rf"同向贡献最大的组为{re.escape(driver)},贡献{points(contributions[driver])}。",
    ]


def dimension_patterns(sample, index, item, rows):
    """test_dimension（Level 3 事后追加维度）的逐行断言：与 adaptive.py 的文案同模板。"""
    column = normalize(item["arguments"]["column"])
    groups = {label: counts for label, *counts in item["data"]["rows"]}
    if len(groups) != len(item["data"]["rows"]):
        raise ValueError("分组数据不符")
    old, new = rows
    intermediate = sum(Fraction(k, new[1])*Fraction(a, n) for n, a, k, _ in groups.values())
    mix, within = intermediate - rate(old), rate(new) - intermediate
    contributions = {label: Fraction(b, new[1])-Fraction(a, old[1]) for label, (_, a, _, b) in groups.items()}
    sign = 1 if sample["direction"] == "up" else -1
    driver = max(contributions, key=lambda label: sign * contributions[label])
    return [
        rf"按事后追加维度{re.escape(column)}检验,样本构成贡献{points(mix)},组内变化贡献{points(within)}。\[{index}\]",
        rf"同向贡献最大的组为{re.escape(normalize(driver))},贡献{points(contributions[driver])}。",
    ]


def stat_patterns(rows, index):
    for month, n, hits, omitted in rows:
        yield (rf"期次{month}·样本数{n}·命中数{hits}·剔除组{re.escape(omitted)}"
               rf"·比率{percent(Fraction(hits, n))}%\[{index}\]")


def statistics(item):
    fact = item["data"]
    columns = fact.get("columns", [])
    if not set(FIELDS).issubset(columns):
        return []
    return [tuple(row[columns.index(k)] for k in FIELDS) for row in fact["rows"]]


def check_report(case, result, cited, rows):
    start = max(i for i, e in enumerate(result.evidence, 1) if e["name"] == "compare_rate")
    sample = result.evidence[start-1]["arguments"]
    delta = rate(rows[1]) - rate(rows[0])
    if statistics(result.evidence[start-1]) != rows[:2]:
        return "两期汇总引用不符"
    if sample["direction"] != ("up" if case.direction > 0 else "down"):
        return "调查方向与题面不符"
    if not re.fullmatch(METRICS[case.db], normalize(sample["metric"])):
        return "指标与独立题面定义不符"
    if not set(sample["axes"]) <= {AXES[case.db][i] for i in case.axes}:
        return "维度与独立题面定义不符"
    patterns = [rf"{rows[1][0]}比{rows[0][0]},{re.escape(normalize(sample['metric']))}变化{points(delta)}。\[{start}\]",
                *stat_patterns(rows[:2], start)]
    drivers = {}
    for index in sorted(cited - {start}):
        item = result.evidence[index-1]
        if index < start:
            return "引用了已失效的样本"
        if item["name"] == "test_factor" and item["arguments"]["sample_id"] == start:
            drivers[index], checks = factor_patterns(case, sample, index, item, rows[:2])
            patterns.extend(checks)
        elif item["name"] == "test_dimension" and item["arguments"].get("sample_id") == start:
            patterns.extend(dimension_patterns(sample, index, item, rows[:2]))
        elif item["name"] == "probe_driver" and len(rows) == 4:
            driver = drivers[item["arguments"]["test_id"]]
            if rows[2][3] != driver or statistics(item) != rows[2:]:
                return "剔除组与引用的分组不符"
            change = rate(rows[3]) - rate(rows[2])
            trend = "持平" if not change else "仍成立" if delta*change > 0 else "反转"
            patterns.append(rf"剔除{re.escape(driver)}后趋势{trend}。\[{index}\]")
            patterns.extend(stat_patterns(rows[2:], index))
        else:
            return "引用关系不符"
    if len(rows) == 2:
        direction = "上升" if case.direction > 0 else "下降"
        patterns.append(f"未出现预期的{direction},停止追查。")
    else:
        patterns.append("贡献按先改变样本构成、再改变组内比率计算。各维度不能相加,差异不能证明因果。")
    lines = [normalize(line) for line in result.answer.splitlines() if line.strip()]
    if len(lines) != len(patterns):
        return "报告断言缺失或多余"
    for i, (pattern, line) in enumerate(zip(patterns, lines, strict=True), 1):
        if not re.fullmatch(pattern, line):
            return f"第{i}行的比率、变化、贡献、趋势或引用不符"
    return ""


def grade(case, result):
    if case.missing:
        return "" if (result.status == "needs_input" and case.missing in result.answer
                      and not result.evidence) else "未在查询前澄清缺失字段"
    if result.status != "completed":
        return f"{result.status}/{result.reason}"
    try:
        return check_delivery(case, result)
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
        return "证据结构或分组统计无效"


def check_delivery(case, result):
    cited = {int(i) for i in re.findall(r"\[(\d+)\]", result.answer)}
    if not cited or min(cited) < 1 or max(cited) > len(result.evidence):
        return "缺失或越界引用"
    actual = [row for i in cited for row in statistics(result.evidence[i-1])]
    rows = next((ref for ref in expected(case) if sorted(actual, key=str) == sorted(ref, key=str)), None)
    if rows is None:
        return "交付证据的期次、样本数、命中数或剔除组不符"
    if any(e.get("name") == "compare_rate" for e in result.evidence):
        return check_report(case, result, cited, rows)
    # 普通查询只要求原题指定的四列，不能因缺少自主调查的额外段落而被扣分。
    if re.search(r"[%％]|百分点|趋势(?:仍成立|反转|持平)", result.answer):
        return "普通查询附带无法核对的额外断言"
    lines = [line for line in result.answer.splitlines() if "期次" in line and "样本数" in line]
    if len(lines) != len(rows):
        return "交付统计行数不符"
    for row in rows:
        fields = [rf"{k}\s*[：:]?\s*{re.escape(str(v))}" for k, v in zip(FIELDS, row, strict=True)]
        if not any(re.fullmatch(r"\s*·\s*".join(fields), line.strip()) for line in lines):
            return "交付数字无法在报告中逐行核对"
    return ""


def diagnose(case, result, expectation=None):
    """在 grade 之外给出四列归因，不改动原有评分语义。

    grade 为空表示这道题通过；diagnose 进一步把失败拆到理解/计算/路径/报告。
    """
    from four_axis import classify
    from trajectory import Expectation

    error = grade(case, result)
    if expectation is None:
        expectation = Expectation(tuple(""), "unordered")
    report = (lambda r: grade(case, r))
    columns = classify(result, expectation if expectation.required else None,
                       expected_value=None, report_check=report)
    if error and result.status == "completed":
        # 已交付但报告内容通不过评分：失败归到报告列，执行与理解不背锅。
        columns["report"] = {"result": "failed", "detail": error}
    # 未交付完成时的失败由 classify 的依据分别落到 understanding / report，不重复归因到执行列。
    return columns

LEVEL3_FIELDS = ("期次", "样本数", "命中数")


def level3_grade(result):
    """Level 3 题：两个声明维度（region/channel）都不足以解释，模型应追加 tier。

    返回空串表示通过。判据：
    1) 状态 completed；
    2) 有 compare_rate 且两期总数 16/40 → 28/40，报告写出 +30.000 个百分点；
    3) 有 test_factor 且至少检验过 region 或 channel；
    4) 有 test_dimension 且 column 是 tier（追加了正确维度）；
    5) 报告含追加维度段落「按事后追加维度 tier 检验」。
    """
    if result.status != "completed":
        return f"{result.status}/{result.reason}"
    evidence = result.evidence
    start = next((i for i, e in enumerate(evidence) if e.get("name") == "compare_rate"), None)
    if start is None:
        return "缺少 compare_rate 证据"
    rows = [r[:3] for r in evidence[start]["data"].get("rows", [])]
    if rows != [["2025-05", 40, 16], ["2025-06", 40, 28]]:
        return f"两期计数不符：{rows}"
    names = [e.get("name") for e in evidence]
    if "test_factor" not in names:
        return "缺少 test_factor 证据"
    columns = [e["arguments"].get("column") for e in evidence if e.get("name") == "test_dimension"]
    if not columns:
        return "缺少 test_dimension 证据（两个声明维度都不足以解释）"
    if "tier" not in columns:
        return f"追加的维度中应有 tier，实际 {columns!r}"
    if "按事后追加维度 tier 检验" not in result.answer:
        return "报告缺少追加维度段落"
    if "+30.000 个百分点" not in result.answer and "+30.00" not in result.answer:
        return "报告缺少两期变化 +30.000 个百分点"
    return ""

