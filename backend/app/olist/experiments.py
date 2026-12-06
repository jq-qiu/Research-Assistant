"""从两期样本查询派生汇总、分组和剔除复查。只向模型返回聚合结果。"""

import asyncio
import re
from typing import Literal

from pydantic import Field
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import find_all_in_scope

from app.planner.drivers import leading_group
from app.tools.base import Arguments, EvidenceContext, MissingEvidence, NeedsInput, Output, Tool, ToolError

from .agent import execute_sql
from .amounts import amount_problem
from .catalog import Catalog, TABLES
from .periods import explicit_months
from .population import summary_sql, validate_sample
from .rates import components, matches, points, rate


class Sample(Arguments):
    metric: str = Field(min_length=1, max_length=42)
    direction: Literal["up", "down"]
    population: str = Field(default="all", min_length=1, max_length=64,
                            description="选择题目指定的分母标识，按提示词的分母清单选取，禁止按命中状态缩小范围。")
    probe_request: str = Field(default="", max_length=120, description=(
        "原样摘录用户要求去掉贡献最大组再复查的短句。只筛选原始样本、否定或未要求复查时留空。"))
    stop_when: Literal["model", "major_mix", "major_within", "major_either"] = Field(
        default="model", description="用户要求找到主要因素就停止时，选构成、组内变化或任一达到一半。否则选 model")
    periods: list[str] = Field(min_length=2, max_length=2, description="明确的前后两个 YYYY-MM，时间升序")
    axes: list[str] = Field(min_length=1, max_length=2, description="分组 a、b 对应的中文名称，按列顺序")
    sql: str = Field(min_length=1, max_length=2600, description="每个样本一行，依次输出 period, entity, hit, a 及可选 b")


class Test(Arguments):
    sample_id: int = Field(ge=1)
    axis: Literal["a", "b"]
    hypothesis: Literal["mix", "within"] = Field(description="mix 为样本构成改变，within 为组内比率改变")


class Probe(Arguments):
    test_id: int = Field(ge=1, description="已核对的分组检验证据编号")


_REMOVE = r"(?:剔除|去掉|移除|排除|去除|拿掉|扣除|除去|不考虑|不计入|不含|不算)"
_DRIVER = r"(?:重点|主要|最大|最高|首要|头号|贡献(?:度)?第一|该组|这(?:一|个)?组|那(?:一|个)?组)"
_DENY = r"(?:不(?:用|必|需(?:要)?|要|再|做|允许|应|可以)?|无需|无须|别|禁止|请勿|避免)(?:再|另外|单独|额外|进行|做)?"


def requires_probe(question: str, quote: str = "") -> bool:
    """只判断重点组复查，原始样本的过滤条件交给样本查询处理。"""
    text = "".join(question.split())
    excerpt = "".join(quote.split())
    if excerpt and excerpt not in text:
        raise ToolError("复查要求必须摘录自用户原文。未要求剔除重点组时将 probe_request 留空。")
    requested = False
    for clause in re.split(r"[，,。；;！？]", text):
        if not clause:
            continue
        if re.search(_DENY + _REMOVE, clause):
            continue
        if re.search(_REMOVE + r"(?:其中|同向|净|总|变化|影响|降幅|增幅|贡献度?|排名|占比|最)?"
                     r"(?:净)?(?:贡献度?)?(?:为|排在|排|的)?" + _DRIVER, clause):
            requested = True
        # 允许模型用题面片段标记其他说法，但单纯的过滤条件不能触发第二次查询。
        if (excerpt and (clause in excerpt or excerpt in clause) and re.search(_DRIVER, clause)
                and re.search(r"剩余|其余|其他|之外|以外|拿走|去掉它|忽略|撇开", clause)):
            requested = True
    return requested


def sample_sql(spec: Sample, catalog: Catalog) -> str:
    if any(not label.strip() or not label.isprintable() or len(label) > 42 or "[" in label
           for label in [spec.metric, *spec.axes]):
        raise ToolError("请提供简短的指标和分组名称。")
    if len(set(spec.axes)) != len(spec.axes):
        raise ToolError("每个分组维度只能列一次。")
    try:
        tree = parse_one(spec.sql, read="sqlite")
        if not isinstance(tree, exp.Select):
            raise ToolError("样本必须是一条 SELECT。可以使用 WITH，最终查询不能使用集合运算。")
        if tree.args.get("limit") or tree.args.get("offset"):
            raise ToolError("请移除 LIMIT 和 OFFSET，保留 WHERE 中的两期范围与题目要求的样本条件后重试。")
        expected = ["period", "entity", "hit", *"ab"[:len(spec.axes)]]
        actual = [item.alias_or_name.lower() for item in tree.selects]
        if actual != expected:
            mismatch = next((i for i, (a, b) in enumerate(zip(actual, expected)) if a != b), None)
            detail = (f"第 {mismatch+1} 列别名应为 {expected[mismatch]}" if mismatch is not None
                      else f"实际 {len(actual)} 列，要求 {len(expected)} 列")
            raise ToolError(f"{detail}。按 axes 中的 {len(spec.axes)} 个维度，依次用 AS 指定 "
                            f"{', '.join(expected)}。保留两期筛选，修正别名或维度数量后重试。")
        for label, item in zip(spec.axes, tree.selects[3:], strict=True):
            column = item.unalias()
            if not any(find_all_in_scope(item, exp.Column)):
                raise ToolError(f"分组“{label}”必须来自真实字段，不能使用常量占位。"
                                "若表结构缺少指定的分组字段，请直接澄清缺失字段。")
            if isinstance(column, exp.Column) and re.fullmatch(r"(?:.*_)?id|entity", column.name, re.I):
                raise ToolError("请选用业务分组，不能直接把身份标识作为维度。")
        # 只检查单一查询的结构。保留 SQLite 原始函数名及日期语义，结尾换行隔开行注释。
        sql = spec.sql.strip().removesuffix(";") + "\n"
    except (SqlglotError, RecursionError, ValueError) as exc:
        raise ToolError("样本 SQL 无法解析，请简化为一个 SQLite SELECT。") from exc
    if set(catalog.counts) == set(TABLES) and (problem := amount_problem({"sql": sql})):
        raise ToolError(problem)
    return sql


def current(evidence, index, kind):
    if not 1 <= index <= len(evidence) or evidence[index-1]["name"] != kind:
        raise MissingEvidence("请引用本轮已成功返回的对应证据编号。")
    if any(e["name"] == "compare_rate" for e in evidence[index:]):
        raise MissingEvidence("样本口径已更新，请使用最新的汇总和分组证据。")
    return evidence[index-1]


def totals(meta: dict) -> list:
    return [r[:3] for r in meta["rows"]]


def consistent(rows, groups):
    parts = components(rows, groups)
    if not parts or sum(a+b for _, a, b in parts) != rate(rows[1]) - rate(rows[0]):
        raise ToolError("分组的样本数、命中数或贡献无法与汇总对账。")
    driver = leading_group(rows, groups)
    if not driver:
        raise ToolError("两期持平，无需继续拆解。")
    return sum(p[1] for p in parts), sum(p[2] for p in parts), driver


def sufficient(rule, rows, mix, within):
    delta = rate(rows[1]) - rate(rows[0])
    effects = {"major_mix": (mix,), "major_within": (within,), "major_either": (mix, within)}
    return any(v * delta > 0 and 2 * abs(v) >= abs(delta) for v in effects.get(rule, ()))


def reconcile(driver, rows, remaining):
    if (not driver.comparable or [r[0] for r in rows] != [r[0] for r in remaining]
            or tuple((r[1], r[2]) for r in remaining) != driver.remaining
            or any(r[3] != driver.label for r in remaining)):
        raise ToolError("剔除复查结果与原始分组及全体样本不一致。")


def experiment_tools(catalog: Catalog):
    async def run(sql):
        return await asyncio.to_thread(execute_sql, catalog, sql)

    async def compare(spec: Sample, ctx: EvidenceContext):
        probe_required = requires_probe(ctx.question, spec.probe_request)
        if (spec.periods[0] >= spec.periods[1]
                or not all(re.fullmatch(r"[1-9]\d{3}-(?:0[1-9]|1[0-2])", p) for p in spec.periods)):
            raise ToolError("必须指定两个不同的 YYYY-MM，按时间先后排列。")
        months = explicit_months(ctx.question)
        if len(months) == 2 and not any(
                all(p.endswith(m) for p, m in zip(spec.periods, pair, strict=True))
                for pair in (months, months[::-1])):
            raise ToolError("样本月份与题面不一致，请按实际指定的两期重查。")
        if not catalog.populations:
            raise NeedsInput("没有可独立核对的分母，请先确认月度主表、月份列和对象主键。")
        population = catalog.populations.get(spec.population)
        if not population:
            raise ToolError("未知的分母标识，请按分母清单和原始问题选择。没有适用的定义时请澄清。")
        source = sample_sql(spec, catalog)
        fact = await run(summary_sql(population, source, spec.periods))
        validate_sample(fact["rows"], spec.periods)
        fact["population"] = {"id": spec.population, "definition": population.definition}
        fact["confirmed"] = matches({"direction": spec.direction}, totals(fact))
        fact["probe_required"] = probe_required
        return Output(f"核实{spec.metric}的变化方向", fact)

    async def test(args: Test, ctx: EvidenceContext):
        sample = current(ctx.evidence, args.sample_id, "compare_rate")
        spec = Sample.model_validate(sample["arguments"])
        rows = totals(sample["data"])
        if not matches(sample["arguments"], rows):
            raise ToolError("变化前提不成立，停止调查。")
        if any(e["name"] == "test_factor" and e["arguments"]["axis"] == args.axis
               for e in ctx.evidence[args.sample_id:]):
            raise ToolError("该维度已检验，直接使用已有结果。")
        pos = "ab".index(args.axis)
        if pos >= len(spec.axes):
            raise ToolError("样本查询中不存在该维度。")
        start, end = spec.periods
        fact = await run(f"""WITH samples AS ({sample_sql(spec, catalog)})
            SELECT CAST({args.axis} AS TEXT) AS 分组,
                   SUM(period='{start}') AS 基期样本, SUM((period='{start}')*hit) AS 基期命中,
                   SUM(period='{end}') AS 本期样本, SUM((period='{end}')*hit) AS 本期命中
            FROM samples GROUP BY 1 ORDER BY 1""")
        if any(not r[0] for r in fact["rows"]):
            raise ToolError("分组存在空值，请明确缺失组的处理方法。")
        mix, within, driver = consistent(rows, fact["rows"])
        fact.update(mix=points(mix), within=points(within), leading=driver.label,
                    contribution=points(driver.contribution), comparable=driver.comparable,
                    sufficient=sufficient(spec.stop_when, rows, mix, within))
        return Output(f"检验{spec.axes[pos]}的构成及组内变化", fact)

    async def probe(args: Probe, ctx: EvidenceContext):
        test = current(ctx.evidence, args.test_id, "test_factor")
        sample = current(ctx.evidence, test["arguments"]["sample_id"], "compare_rate")
        if not sample["data"]["probe_required"]:
            raise ToolError("本次未要求剔除重点组，不要追加复查。请按当前假设和停止条件判断是否完成。")
        rows = totals(sample["data"])
        _, _, driver = consistent(rows, test["data"]["rows"])
        if not driver.comparable:
            raise NeedsInput("剔除重点组后至少一期没有样本，请换一个分组维度。")
        axis = Test.model_validate(test["arguments"]).axis
        spec = Sample.model_validate(sample["arguments"])
        label = driver.label.replace("'", "''")
        fact = await run(f"""WITH samples AS ({sample_sql(spec, catalog)})
            SELECT period AS 期次, COUNT(*) AS 样本数, SUM(hit) AS 命中数, '{label}' AS 剔除组
            FROM samples WHERE CAST({axis} AS TEXT)<>'{label}' GROUP BY period ORDER BY period""")
        reconcile(driver, rows, fact["rows"])
        return Output("剔除同向贡献最大的组后独立复查", fact)

    return (
        Tool("compare_rate", "用单条样本查询核实两期比率。有效样本必须唯一，hit 为整数 0 或 1。", Sample,
             compare, uses_evidence=True, retry_on_timeout=False),
        Tool("test_factor", "从最新汇总选一个分组假设检验，分别计算样本构成、组内变化及重点组。", Test,
             test, uses_evidence=True, retry_on_timeout=False),
        Tool("probe_driver", "从分组检验找出同向净贡献最大的组，剔除后重查两期，比对剩余分子分母。", Probe,
             probe, uses_evidence=True, retry_on_timeout=False),
    )
