"""从两期样本查询派生汇总、分组和剔除复查。只向模型返回聚合结果。"""

import asyncio
from dataclasses import asdict, replace
from hashlib import sha256
import json
import re
from typing import Literal

from pydantic import Field
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import find_all_in_scope

from app.planner.drivers import leading_group
from app.tools.base import Arguments, EvidenceContext, MissingEvidence, NeedsInput, Output, Tool, ToolError

from .agent import execute_sql
from . import coverage
from .amounts import amount_problem
from .catalog import Catalog
from .hit_condition import check_threshold
from .order_hit import CountRule, order_count
from .measurement import MeasurementRule, measurement_rule
from .population import summary_sql, validate_sample
from .rate_memory import STATE
from .rate_task import FactorPath, RateTask, check_request, constraints
from .rates import components, major, matches, points, rate


class SampleQuery(Arguments):
    sql: str = Field(default="", max_length=2600,
                     description="每个样本一行，依次输出 period, entity, hit, a 及可选 b；留空按登记口径编译")


class Sample(RateTask):
    # 留空时由程序按 population 与登记指标/计数规则编译，不让模型自由写 SQL。
    sql: str = Field(default="", max_length=2600, description="样本 SQL；留空则按登记口径编译")


class PlannedSample(Sample):
    # 只能由本地规划器注入，模型端参数仍只有 SQL。
    carry: dict | None = None


class Test(Arguments):
    sample_id: int = Field(ge=1)
    axis: Literal["a", "b"]
    hypothesis: Literal["mix", "within"] = Field(description="mix 为样本构成改变，within 为组内比率改变")


class Probe(Arguments):
    test_id: int = Field(ge=1, description="已核对的分组检验证据编号")


class Dimension(Arguments):
    sample_id: int = Field(ge=1, description="最新 compare_rate 证据编号")
    column: str = Field(min_length=1, max_length=64, description="候选维度清单中的字段名")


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
        if re.search(_DENY + _REMOVE, clause) or re.search(_DENY + r"(?:对|把|将).{0,18}" + _REMOVE, clause):
            continue
        if (re.search(_REMOVE + r"(?:掉)?(?:这个|那个|其中)?(?:同向|净|总|变化|影响|降幅|增幅|贡献度?|排名|占比|最)?"
                      r"(?:净)?(?:贡献度?)?(?:为|排在|排|的)?" + _DRIVER, clause)
                or re.search(_DRIVER + r"(?:的)?(?:那个|这个)?(?:买家州|州|地区|仓库|组|分组)?" + _REMOVE, clause)):
            requested = True
        # 允许模型用题面片段标记其他说法，但单纯的过滤条件不能触发第二次查询。
        if (excerpt and (clause in excerpt or excerpt in clause) and re.search(_DRIVER, clause)
                and re.search(r"剩余|其余|其他|之外|以外|拿走|去掉它|忽略|撇开", clause)):
            requested = True
    return requested


def probe_denied(question: str) -> bool:
    """用户是否明确否定了剔除重点组复查（如「不用去掉重点组」）。"""
    text = "".join(question.split())
    return any(re.search(_DENY + _REMOVE, clause)
               or re.search(_DENY + r"(?:对|把|将).{0,18}" + _REMOVE, clause)
               for clause in re.split(r"[，,。；;！？]", text) if clause)


def probe_intent(question: str, probe_request: str = "", declared: bool | None = None) -> bool:
    """复查意图的唯一来源：正则读原话为准，规划器声明仅在正则未识别且非否定时补位。"""
    if requires_probe(question, probe_request):
        return True
    if declared is True and not probe_denied(question):
        return True
    return False


def compile_sample(spec: Sample, catalog: Catalog, question: str, rule, *, population=None) -> str:
    """模型未写 SQL 时按登记口径生成样本查询：分母表的月份与主键 + 命中字段表达式 + 各维度列。"""
    from .measurement import number
    from . import dimensions as dims

    population = population or catalog.populations.get(spec.population)
    if not population:
        raise ToolError("未登记该分母，不能自动编译样本查询。")
    base_table, entity, _ = dims._base(population)
    # population 的 month / entity / condition 自带表别名（如 o.order_id）；沿用同一别名。
    alias = population.entity.split(".")[0] if "." in population.entity else None
    qual = f"{alias}." if alias else f'"{base_table}".'
    source = f'"{base_table}" {alias}' if alias else f'"{base_table}"'
    selects = [f"{population.month} AS period", f"{population.entity} AS entity"]
    joins = []
    if isinstance(rule, (MeasurementRule, CountRule)):
        if isinstance(rule, CountRule):
            # CountRule 的计数来自按订单预聚合的 order_totals（field 为 items/payments）。
            rule_table, rule_entity = "order_totals", "order_id"
        else:
            rule_table, rule_entity = rule.table, rule.entity
        piece = f'{rule_table}."{rule.field}"'
        if rule_table != base_table:
            joins.append(f'JOIN "{rule_table}" ON "{rule_table}"."{rule_entity}"='
                         f'{qual}{dims.quoted(dims.unquote(population.entity.split(".")[-1]))}')
        # 任一分母表缺失该实体的明细行等价于 0（与 audit_sql 的 missing_zero=True 一致），
        # 否则 NULL 比较会产生 NULL hit，被 validate_sample 判为无效。
        selects.append(f"(COALESCE({piece},0) {rule.op} {number(rule.value)}) AS hit")
    else:
        raise ToolError("该指标未登记数值门槛或计数口径，不能自动编译样本查询，请补充登记或手写 SQL。")
    candidates = {c.column.lower(): c for c in dims.candidates(catalog)
                  if c.groupable or c.aggregate}
    for pos, (label, column) in enumerate(zip(spec.axes, spec.axis_columns, strict=True)):
        candidate = candidates.get(column.lower())
        if candidate is None:
            raise ToolError(f"分组“{label}”的来源字段 {column} 不在候选维度中，不能自动编译。")
        if candidate.aggregate:
            # fan-out 维度：先按实体取代表值再 join，避免放大样本。
            sub = candidate.aggregate_sql(base_table, entity, alias)
            joins.append(f"JOIN {sub} dim_{pos} ON dim_{pos}.entity={qual}{dims.quoted(entity)}")
            value = f"dim_{pos}.label"
        elif candidate.hops:
            joins.append(candidate.joins_sql(base_table, alias))
            value = candidate.value_sql()
        else:
            value = f'{qual}{dims.quoted(candidate.column)}'
        selects.append(f"{value} AS {'ab'[pos]}")
    where = [f"{population.month} IN ('{spec.periods[0]}', '{spec.periods[1]}')"]
    if population.condition and population.condition != "1":
        where.append(f"({population.condition})")
    return "SELECT " + ", ".join(selects) + f" FROM {source} " + " ".join(joins) + " WHERE " + " AND ".join(where)


def sample_sql(spec: Sample, catalog: Catalog, question: str = "", *, count_rule: CountRule | MeasurementRule | None = None) -> str:
    if any(not label.strip() or not label.isprintable() or len(label) > 42 or "[" in label
           for label in [spec.metric, *spec.axes]):
        raise ToolError("请提供简短的指标和分组名称。")
    if len(set(spec.axes)) != len(spec.axes):
        raise ToolError("每个分组维度只能列一次。")
    rule = count_rule or measurement_rule(catalog, spec, question)
    text = spec.sql.strip()
    if not text:
        text = compile_sample(spec, catalog, question, rule)
        spec = spec.model_copy(update={"sql": text})
    try:
        tree = parse_one(spec.sql.strip(), read="sqlite")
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
        count_rule = count_rule or measurement_rule(catalog, spec, question)
        if isinstance(count_rule, MeasurementRule):
            count_rule.validate(tree, catalog)
        else:
            check_threshold(question, spec.hit_definition, tree.selects[2].unalias())
            if count_rule:
                count_rule.validate(tree)
        for pos, (label, item) in enumerate(zip(spec.axes, tree.selects[3:], strict=True)):
            column = item.unalias()
            fields = {c.name.lower() for c in find_all_in_scope(item, exp.Column)}
            if not fields:
                raise ToolError(f"分组“{label}”必须来自真实字段，不能使用常量占位。"
                                "若表结构缺少指定的分组字段，请直接澄清缺失字段。")
            if spec.axis_columns and spec.axis_columns[pos].lower() not in fields:
                # 编译路径的 aggregate 维度选中 dim_N.label（label 来自聚合子查询），
                # 只对这类聚合别名放行；其余列名仍必须直接出现在分组表达式里。
                aggregate_alias = (isinstance(column, exp.Column) and column.name.lower() == "label"
                                   and re.fullmatch(r"dim_\d+", column.table.lower() if column.table else ""))
                whole = {c.name.lower() for c in tree.find_all(exp.Column)}
                if not (aggregate_alias and spec.axis_columns[pos].lower() in whole):
                    raise ToolError(f"分组“{label}”必须使用已确认的字段 {spec.axis_columns[pos]}，请修正分组表达式。")
            if isinstance(column, exp.Column) and re.fullmatch(r"(?:.*_)?id|entity", column.name, re.I):
                raise ToolError("请选用业务分组，不能直接把身份标识作为维度。")
        # 只检查单一查询的结构。保留 SQLite 原始函数名及日期语义，结尾换行隔开行注释。
        sql = spec.sql.strip().removesuffix(";") + "\n"
    except (SqlglotError, RecursionError, ValueError) as exc:
        raise ToolError("样本 SQL 无法解析，请简化为一个 SQLite SELECT。") from exc
    if catalog.official_olist and (problem := amount_problem({"sql": sql})):
        raise ToolError(problem)
    return sql


def current(evidence, index, kind):
    if not 1 <= index <= len(evidence) or evidence[index-1]["name"] != kind:
        raise MissingEvidence("请引用本轮已成功返回的对应证据编号。")
    # 后出现的样本只有在 sample_key 不同时才作废旧证据；重复查询同一口径不影响。
    later = [e for e in evidence[index:] if e["name"] == "compare_rate"]
    if later:
        old_key = evidence[index-1]["data"].get("sample_key")
        new_key = later[-1]["data"].get("sample_key")
        if old_key is None or new_key != old_key:
            raise MissingEvidence("样本口径已更新，请使用最新的汇总和分组证据。")
    return evidence[index-1]


def totals(meta: dict) -> list:
    return [r[:3] for r in meta["rows"]]


def sample_key(spec: "Sample") -> str:
    """样本定义的关键参数指纹。与计划版本无关，只反映数据范围是否变化。"""
    try:
        normalized = parse_one(spec.sql, read="sqlite").sql(dialect="sqlite")
    except (SqlglotError, RecursionError, ValueError):
        normalized = spec.sql
    payload = {
        "population": spec.population,
        "periods": spec.periods,
        "buyer_state": spec.buyer_state,
        "hit_definition": spec.hit_definition,
        "sql": normalized,
    }
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def consistent(rows, groups):
    parts = components(rows, groups)
    if not parts or sum(a+b for _, a, b in parts) != rate(rows[1]) - rate(rows[0]):
        raise ToolError("分组的样本数、命中数或贡献无法与汇总对账。")
    driver = leading_group(rows, groups)
    if not driver:
        raise ToolError("两期持平，无需继续拆解。")
    return sum(p[1] for p in parts), sum(p[2] for p in parts), driver


def sufficient(rule, rows, mix, within, *, hypothesis="mix"):
    """按停止判据判断当前检验是否达到「主要因素」。

    rule 为 model / tested 表示没有固定的「过半」判据，返回 False（是否继续由模型决定，
    evaluate 的 explicit_stop 也必须保持 False）。只要显式判据才可能返回 True。
    追加维度（test_dimension）的展示字段与 test_factor 共用同一函数。
    """
    delta = rate(rows[1]) - rate(rows[0])
    effects = {"major_mix": (mix,), "major_within": (within,), "major_either": (mix, within),
               "tested": (mix, within)}
    return any(major(v, delta) for v in effects.get(rule, ()))


def reconcile(driver, rows, remaining):
    if (not driver.comparable or [r[0] for r in rows] != [r[0] for r in remaining]
            or tuple((r[1], r[2]) for r in remaining) != driver.remaining
            or any(r[3] != driver.label for r in remaining)):
        raise ToolError("剔除复查结果与原始分组及全体样本不一致。")


def experiment_tools(catalog: Catalog, *, planned: bool = False):
    sample_type = PlannedSample if planned else Sample

    async def run(sql):
        return await asyncio.to_thread(execute_sql, catalog, sql)

    async def compare(spec: Sample, ctx: EvidenceContext):
        carry = spec.carry if planned else None
        if carry:
            probe_required = carry["probe"]
        else:
            # 正则（读用户原话）为准，规划器声明仅在正则未识别且非否定时补位。
            probe_required = probe_intent(ctx.question, spec.probe_request, spec.probe_required)
        check_request(spec, ctx.question)
        comparison, path = constraints(ctx.question, spec.periods, spec.axes, spec.stop_when, carry)
        if not catalog.populations:
            raise NeedsInput("没有可独立核对的分母，请先确认月度主表、月份列和对象主键。")
        population = catalog.populations.get(spec.population)
        if not population:
            raise ToolError("未知的分母标识，请按分母清单和原始问题选择。没有适用的定义时请澄清。")
        if not carry:
            state = STATE.search("".join(ctx.question.split()))
            if spec.buyer_state != (state[1].upper() if state else None):
                raise ToolError("买家州筛选与用户要求不符。")
        if spec.buyer_state:
            if not catalog.official_olist:
                raise NeedsInput("这份数据未登记买家州筛选。")
            condition = ("o.customer_id IN (SELECT customer_id FROM customers "
                         f"WHERE customer_state='{spec.buyer_state}')")
            population = replace(population, definition=f"{population.definition}，买家州 {spec.buyer_state}",
                                 condition=f"({population.condition}) AND {condition}")
        rule = order_count(catalog, spec, ctx.question, population_locked=bool(carry)) or measurement_rule(catalog, spec, ctx.question)
        if not spec.sql.strip():
            # 模型没写 SQL：按登记的分母、命中规则与维度列编译，不再让它自由拼 SQL。
            # 用已按 buyer_state 收窄后的 population，避免编译出来的样本漏掉州筛选。
            spec = spec.model_copy(update={"sql": compile_sample(spec, catalog, ctx.question, rule,
                                                                  population=population)})
        source = sample_sql(spec, catalog, ctx.question, count_rule=rule)
        fact = await run(summary_sql(population, source, spec.periods, rule))
        validate_sample(fact["rows"], spec.periods, check_hits=bool(rule))
        if rule:
            fact["hit_check" if isinstance(rule, CountRule) else "measurement_check"] = rule.describe()
        fact["comparison"] = comparison
        fact["factor_path"] = asdict(path)
        fact["population"] = {"id": spec.population, "definition": population.definition}
        fact["confirmed"] = matches({"direction": spec.direction}, totals(fact))
        fact["sample_key"] = sample_key(spec)
        # 编译路径下模型没写 sql，把编译出的样本 SQL 留在证据里供审计（arguments.sql 仍是空串）。
        fact["sample_sql"] = spec.sql
        fact["probe_required"] = probe_required
        fact["metric"] = spec.metric
        fact["hit_definition"] = spec.hit_definition
        if isinstance(rule, CountRule):
            # 从原始订单日期取得覆盖信息，样本与命中仍使用已逐单核对的本轮查询。
            dated = f"""SELECT s.period AS m, s.hit, CAST(strftime('%d',o.order_purchase_timestamp) AS INTEGER) AS d
                        FROM ({source}) s JOIN orders o ON o.order_id=s.entity"""
            window = await run(coverage.summary_sql(
                {"mode": "ratio", "target": spec.periods[1], "baseline": spec.periods[0]}, dated))
            check = coverage.assess("ratio", window["rows"])
            fact["window_check"] = {**window, **asdict(check)}
        delta = rate(fact["rows"][1]) - rate(fact["rows"][0])
        next_step = "继续检验分组" if fact["confirmed"] else "未出现预期变化，停止归因"
        if fact.get("window_check", {}).get("blocked"):
            next_step = "比较窗口影响结论，暂停整月归因"
        return Output(f"{comparison['target']} 比 {comparison['baseline']}，{spec.metric}变化 {points(delta)}。{next_step}。", fact)

    async def test(args: Test, ctx: EvidenceContext):
        sample = current(ctx.evidence, args.sample_id, "compare_rate")
        spec = sample_type.model_validate(sample["arguments"])
        rows = totals(sample["data"])
        if sample["data"].get("window_check", {}).get("blocked"):
            raise ToolError("比较窗口影响结论，暂停整月归因。请先核实数据截止时间。")
        if not matches(sample["arguments"], rows):
            raise ToolError("变化前提不成立，停止调查。")
        # 同一口径的重复汇总视为同一条证据链：链内已检验过的维度不再重复检验。
        key = sample["data"].get("sample_key")
        if key is None:
            chain = args.sample_id
            tests = [e for e in ctx.evidence[args.sample_id:] if e["name"] == "test_factor"]
        else:
            chain = next((i for i, e in enumerate(ctx.evidence, 1)
                          if e["name"] == "compare_rate" and e["data"].get("sample_key") == key
                          and i <= args.sample_id), args.sample_id)
            tests = [e for e in ctx.evidence[chain-1:] if e["name"] == "test_factor"
                     and e["arguments"].get("sample_id") in {
                         i for i, x in enumerate(ctx.evidence, 1)
                         if x["name"] == "compare_rate" and x["data"].get("sample_key") == key}]
        tested = {e["arguments"]["axis"] for e in tests}
        path = FactorPath(**sample["data"]["factor_path"])
        if reason := path.blocked(args.axis, tested, any(e["data"]["sufficient"] for e in tests)):
            raise MissingEvidence(reason)
        if args.axis in tested:
            raise ToolError("该维度已检验，直接使用已有结果。")
        pos = "ab".index(args.axis)
        if pos >= len(spec.axes):
            raise ToolError("样本查询中不存在该维度。")
        start, end = spec.periods
        fact = await run(f"""WITH samples AS ({sample_sql(spec, catalog, ctx.question)})
            SELECT CAST({args.axis} AS TEXT) AS 分组,
                   SUM(period='{start}') AS 基期样本, SUM((period='{start}')*hit) AS 基期命中,
                   SUM(period='{end}') AS 本期样本, SUM((period='{end}')*hit) AS 本期命中
            FROM samples GROUP BY 1 ORDER BY 1""")
        if any(not r[0] for r in fact["rows"]):
            raise ToolError("分组存在空值，请明确缺失组的处理方法。")
        mix, within, driver = consistent(rows, fact["rows"])
        fact.update(mix=points(mix), within=points(within), leading=driver.label,
                    contribution=points(driver.contribution), comparable=driver.comparable,
                    sufficient=sufficient(path.criterion(args.hypothesis), rows, mix, within),
                    parent_id=args.sample_id, dimension_id=args.axis, sample_key=sample["data"]["sample_key"])
        progress = f"按{spec.axes[pos]}检验，构成贡献 {points(mix)}，组内变化贡献 {points(within)}。"
        if fact["sufficient"]:
            progress += "已达到本次主要因素判据。"
        return Output(progress, fact)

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
        spec = sample_type.model_validate(sample["arguments"])
        if spec.probe_target and axis != spec.probe_target:
            raise ToolError("用户指定复查的是其他分组，请对那一组的 test_factor 证据调用 probe_driver。")
        label = driver.label.replace("'", "''")
        fact = await run(f"""WITH samples AS ({sample_sql(spec, catalog, ctx.question)})
            SELECT period AS 期次, COUNT(*) AS 样本数, SUM(hit) AS 命中数, '{label}' AS 剔除组
            FROM samples WHERE CAST({axis} AS TEXT)<>'{label}' GROUP BY period
            ORDER BY period='{spec.periods[0]}' DESC""")
        reconcile(driver, rows, fact["rows"])
        delta = rate(fact["rows"][1]) - rate(fact["rows"][0])
        trend = "持平" if not delta else "仍成立" if delta * (rate(rows[1])-rate(rows[0])) > 0 else "反转"
        return Output(f"剔除 {driver.label} 后变化 {points(delta)}，趋势{trend}。",
                      {**fact, "probe_axis": axis, "probe_target": spec.probe_target,
                       "parent_id": args.test_id, "dimension_id": axis,
                       "sample_key": sample["data"]["sample_key"]})

    async def dimension(args: Dimension, ctx: EvidenceContext):
        # Level 3：证据不足时事后追加一个新的候选维度（不预先写进样本 SQL）。
        from . import dimensions as dims

        sample = current(ctx.evidence, args.sample_id, "compare_rate")
        spec = sample_type.model_validate(sample["arguments"])
        if sample["data"].get("window_check", {}).get("blocked"):
            raise ToolError("比较窗口影响结论，暂停整月归因。请先核实数据截止时间。")
        if not matches(sample["arguments"], totals(sample["data"])):
            raise ToolError("变化前提不成立，停止调查。")
        from .rate_task import FactorPath
        path = FactorPath(**sample["data"]["factor_path"])
        tested_axes = {e["arguments"]["axis"] for e in ctx.evidence
                       if e["name"] == "test_factor"
                       and e["arguments"].get("sample_id") == args.sample_id}
        if (path.order != "free" or path.stop != "model"
                or not tested_axes or not set("ab"[:len(spec.axes)]) <= tested_axes):
            raise ToolError("追加维度只用于未限定顺序和停止条件、且已查完已声明维度的调查。")
        candidate = next((c for c in dims.candidates(catalog)
                          if c.column.lower() == args.column.lower()
                          and (c.groupable or c.aggregate)), None)
        if candidate is None:
            raise ToolError("该字段不在候选维度中，请从候选维度清单选择 groupable 或 aggregate 的字段。")
        tested = {e["arguments"].get("column", "").lower() for e in ctx.evidence
                  if e["name"] == "test_dimension"
                  and e["arguments"].get("sample_id") == args.sample_id}
        if candidate.column.lower() in tested:
            raise ToolError("该维度已检验，直接使用已有结果。")
        population = catalog.populations.get(spec.population) or next(iter(catalog.populations.values()))
        base_table, entity, _ = dims._base(population)
        base_ref = f"{dims.quoted(base_table)}"
        if candidate.aggregate:
            # 一对多维度：先按实体取代表值再 join，避免放大样本（每个实体仍只有一行）。
            dim_sql = ("SELECT agg.entity AS entity, agg.label AS label FROM "
                       + candidate.aggregate_sql(base_table, entity) + " agg")
        else:
            joins = candidate.joins_sql(base_table)
            dim_sql = (f"SELECT {base_ref}.{dims.quoted(entity)} AS entity, "
                       f"{candidate.value_sql()} AS label FROM {base_ref} {joins}".strip())
        start, end = spec.periods
        fact = await run(f"""WITH samples AS ({sample_sql(spec, catalog, ctx.question)}),
            dim AS ({dim_sql})
            SELECT CAST(dim.label AS TEXT) AS 分组,
                   SUM(period='{start}') AS 基期样本, SUM((period='{start}')*hit) AS 基期命中,
                   SUM(period='{end}') AS 本期样本, SUM((period='{end}')*hit) AS 本期命中
            FROM samples LEFT JOIN dim ON dim.entity=samples.entity GROUP BY 1 ORDER BY 1""")
        if any(not r[0] for r in fact["rows"]):
            raise ToolError("分组存在空值，请明确缺失组的处理方法。")
        rows = totals(sample["data"])
        mix, within, driver = consistent(rows, fact["rows"])
        hypothesis = "mix"
        fact.update(mix=points(mix), within=points(within), leading=driver.label,
                    contribution=points(driver.contribution), comparable=driver.comparable,
                    # 展示用通用阈值（同向过半），不参与 evaluate 的 explicit_stop。
                    sufficient=sufficient("major_either", rows, mix, within),
                    parent_id=args.sample_id, dimension_id=candidate.column,
                    axis_label=f"{candidate.table}.{candidate.column}",
                    sample_key=sample["data"]["sample_key"])
        progress = f"按 {candidate.column} 检验，构成贡献 {points(mix)}，组内变化贡献 {points(within)}。"
        return Output(progress, fact)

    return (
        Tool("compare_rate", "用单条样本查询核实两期比率。有效样本必须唯一，hit 为整数 0 或 1。", sample_type,
             compare, uses_evidence=True, retry_on_timeout=False, model_input=SampleQuery if planned else None),
        Tool("test_factor", "从最新汇总选一个分组假设检验，分别计算样本构成、组内变化及重点组。", Test,
             test, uses_evidence=True, retry_on_timeout=False),
        Tool("probe_driver", "从分组检验找出同向净贡献最大的组，剔除后重查两期，比对剩余分子分母。", Probe,
             probe, uses_evidence=True, retry_on_timeout=False),
        Tool("test_dimension", "证据不足以解释时，从候选维度清单追加检验一个未在样本中预留的维度。",
             Dimension, dimension, uses_evidence=True, retry_on_timeout=False),
    )
