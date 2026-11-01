"""对比两个自然月的比率，先验证方向，再分解人群占比和组内比率的影响。"""

from fractions import Fraction
import re

from app.planner.drivers import leading_group
from app.tools.registry import Review

from . import coverage
from .periods import MONTH, periods_sql
from .semantics import DIMENSIONS, RATIO_AXES, metric_for
from .steps import QueryPlan


LABELS = {key: f"按{DIMENSIONS[key].name}分解比率变化" for key in RATIO_AXES}
AUDIT = """核对用户问题、scope、报告和本轮汇总证据。只返回 JSON。历史只帮助理解追问。
核对指标、范围、比较方向和基准，省略年份取最近有签收订单的同月，追问继承 scope 的年月和间隔。
先比较两期命中数与样本数之比。用户假设与事实不符时，应认可报告纠正前提后停止调查。
每个维度分别对账，分组结果依次是基期样本数、命中数、目标期样本数、命中数。报告展示贡献最大的部分组。
若有剔除组的复查证据，按月核对剩余样本数与命中数，允许剔除后趋势反转。
报告中的百分点使用未舍入的原始比率计算。不同维度相互重叠，不能相加或声称业务因果。
通过返回 {"decision":"approve","feedback":""}，口径不符时返回 {"decision":"clarify","feedback":"需要确认的问题"}。
""" + coverage.AUDIT + """
本次口径如下。
"""


def query(scope: dict, axis: str | None = None, *, exclude: str | None = None) -> str:
    metric = metric_for(scope)
    if scope["mode"] in coverage.ORDER_MODES and axis is None and exclude is None:
        return coverage.summary_sql(scope, metric.samples)
    source = f"{periods_sql(scope)}, samples AS ({metric.samples})"
    if axis is not None and axis not in LABELS:
        raise ValueError("不支持的分组维度")
    if axis is None or exclude is not None:
        condition = ""
        if exclude is not None:
            if axis is None:
                raise ValueError("剔除组必须指定维度")
            value = exclude.replace("'", "''")
            condition = f" AND s.{axis}<>'{value}'"
        return f"""{source}
        SELECT p.month, COUNT(s.hit) AS n, SUM(s.hit) AS hits, {metric.complete} AS complete
        FROM periods p LEFT JOIN samples s ON s.m=p.month{condition} GROUP BY p.seq,p.month ORDER BY p.seq"""
    return f"""{source}
    SELECT s.{axis} AS label, SUM(p.seq=0) AS n0, SUM((p.seq=0)*s.hit) AS hits0,
           SUM(p.seq=1) AS n1, SUM((p.seq=1)*s.hit) AS hits1
    FROM periods p JOIN samples s ON s.m=p.month GROUP BY s.{axis} ORDER BY label"""


def problem(rows: list, mode: str = "") -> str:
    if mode in coverage.ORDER_MODES:
        if any(len(row) != 11 for row in rows):
            return "缺少下单日覆盖信息，无法核实时间范围。"
        if error := coverage.empty_month(rows, "符合口径的有效样本"):
            return error
    if len(rows) != 2 or any(not m or len(m) != 7 or not re.fullmatch(MONTH, m) or not n
                             or hits is None or not 0 <= hits <= n for m, n, hits, *_ in rows):
        return "至少一期缺少有效样本，无法计算比率。请指定有数据的两个月。"
    if rows[0][0] >= rows[1][0]:
        return "请指定早于调查月的基准月。"
    if not all(r[3] for r in rows):
        return "数据未覆盖完整观察期，请选择更早的首购月，避免把尚未观察到的回访算作流失。"
    return ""


def rate(row: list) -> Fraction:
    return Fraction(row[2], row[1])


def matches(scope: dict, rows: list) -> bool:
    change = rate(rows[1]) - rate(rows[0])
    return change > 0 if scope["direction"] == "up" else change < 0


def major(effect, delta) -> bool:
    """「主要因素」判据：贡献与总变化同向且至少为总变化的一半。

    两套调查（月度 hypotheses 与两期 rates/experiments）共用同一阈值定义，
    避免同一判据各写一份阈值。
    """
    return bool(delta) and effect * delta > 0 and 2 * abs(effect) >= abs(delta)


def components(rows: list, groups: list) -> list[tuple[str, Fraction, Fraction]]:
    """先按基期组内率替换样本占比，再替换组内率。仅出现一期的组只计构成变化。"""
    if (len({g[0] for g in groups}) != len(groups) or
            any(not (0 <= a <= n and 0 <= b <= k and n + k) for _, n, a, k, b in groups) or
            [sum(g[i] for g in groups) for i in range(1, 5)] != [*rows[0][1:3], *rows[1][1:3]]):
        return []
    parts = []
    for label, n, a, k, b in groups:
        w0, w1 = Fraction(n, rows[0][1]), Fraction(k, rows[1][1])
        before = Fraction(a, n) if n else Fraction(b, k)
        after = Fraction(b, k) if k else before
        parts.append((label, (w1 - w0) * before, w1 * (after - before)))
    return parts


def schedule(scope: dict, evidence: list[dict], gaps: set[str]) -> list[dict]:
    metric = metric_for(scope)
    plan = QueryPlan({**LABELS, "summary": f"核对{metric.name}和样本量", "probe": "剔除重点组复查趋势"}, evidence)
    rows = plan.add("summary", query(scope), "summary", [])
    if (rows and not problem(rows, scope["mode"]) and matches(scope, rows)
            and not coverage.assess(scope["mode"], rows).blocked):
        for axis in scope["focus"] or ["regions"]:
            groups = plan.add(axis, query(scope, axis), "rate_confirmed", ["summary"])
            if not groups:
                continue
            parts = components(rows, groups)
            driver = leading_group(rows, groups) if parts else None
            if driver and driver.comparable and (scope.get("probe") or (
                    not scope["focus"] and abs(driver.contribution) > abs(rate(rows[1]) - rate(rows[0])))):
                plan.add("probe", query(scope, axis, exclude=driver.label), "probe_driver", [axis])
            if scope["focus"]:
                continue
            # 同一地区内的变化与地区构成变化方向相反，换另一种分组检查。
            if sum(p[1] for p in parts) * sum(p[2] for p in parts) < 0:
                plan.add("basket", query(scope, "basket"), "rate_offset", [axis])
    return plan.finish()


def points(value: Fraction) -> str:
    return f"{100 * value:+.3f} 个百分点"


def verify(scope: dict, evidence: list[dict]) -> Review:
    steps = schedule(scope, evidence, set())[:-1]
    if any(len(s["evidence_ids"]) != 1 for s in steps):
        return Review("missing_rate_evidence", clarification="缺少唯一的比率计算依据，请重新发起调查。")
    ids = [s["evidence_ids"][0] for s in steps]
    facts = tuple(evidence[i-1]["data"] for i in ids)
    rows = facts[0]["rows"]
    error = problem(rows, scope["mode"])
    if error:
        return Review("incomplete_period", clarification=error)
    metric = metric_for(scope)
    old, new = rows
    change = rate(new) - rate(old)
    lines = [f"{new[0]} 比 {old[0]}，{metric.name}变化 {points(change)}。[{ids[0]}]",
             f"{old[2]:,}/{old[1]:,}（{rate(old):.3%}）→ {new[2]:,}/{new[1]:,}（{rate(new):.3%}）。",
             metric.definition]
    check = coverage.assess(scope["mode"], rows)
    if check.lines:
        lines.extend(["", *check.lines])
    if check.blocked:
        return Review("window_sensitive", "\n".join(lines), facts=facts, sources=((ids[0],),))
    if not matches(scope, rows):
        expected = "上升" if scope["direction"] == "up" else "下降"
        lines.append(f"未出现预期的{expected}，停止追查。")
    drivers = {}
    for step, index, fact in zip(steps[1:], ids[1:], facts[1:], strict=True):
        if step["id"] == "probe":
            driver = drivers[step["depends_on"][0]]
            remaining = fact["rows"]
            if (problem(remaining) or [r[0] for r in remaining] != [old[0], new[0]]
                    or tuple((n, hits) for _, n, hits, _ in remaining) != driver.remaining):
                return Review("probe_mismatch", clarification="剔除后的样本量或命中数无法与原始分组对账。")
            before, after = map(rate, remaining)
            trend = "持平" if before == after else "趋势仍成立" if matches(scope, remaining) else "趋势反转"
            (_, n0, h0, _), (_, n1, h1, _) = remaining
            lines.append(f"剔除同向贡献最大的组 {driver.label} 后，{before:.3%} → {after:.3%}，{trend}。"
                         f"剩余命中数/样本数为 {h0:,}/{n0:,} → {h1:,}/{n1:,}。[{index}]")
            if h0 == h1 and before != after:
                lines.append(f"两期命中数相同，比率变化来自样本数{'减少' if n1 < n0 else '增加'}。")
            continue
        parts = components(rows, fact["rows"])
        if not parts or sum(a+b for _, a, b in parts) != change:
            return Review("rate_mismatch", clarification="分组样本量、命中数或贡献与全站不一致，请检查关联。")
        mix = sum(a for _, a, _ in parts)
        lines.extend(["", f"{step['label']} [{index}]",
                      f"样本构成变化贡献 {points(mix)}，组内比率变化贡献 {points(change - mix)}。"])
        ranked = sorted(parts, key=lambda p: (p[1]+p[2]), reverse=change > 0)
        for label, composition, within in ranked[:3]:
            if (composition + within) * change > 0:
                lines.append(f"{label} 合计贡献 {points(composition + within)}。")
        driver = drivers[step["id"]] = leading_group(rows, fact["rows"])
        if scope.get("probe") and driver and not driver.comparable:
            lines.append(f"剔除 {driver.label} 后至少一期没有样本，无法复查趋势。")
    if len(facts) > 1:
        lines.append("先改变各组样本占比，再改变组内比率。仅出现一期的组计入构成变化。每个维度最多列出三组，"
                     "不同维度不能相加。贡献只描述差异，无法证明业务因果。")
    return Review("rate_investigation", "\n".join(lines), facts=facts, sources=tuple((i,) for i in ids))
