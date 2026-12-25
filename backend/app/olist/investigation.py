"""提取月度调查目标并管理跨轮调查范围。"""

import json
import re
from typing import Literal

from pydantic import Field, ValidationError

from app.retrieval.business import OLIST
from app.retrieval.hybrid import HybridSearch
from app.tools.base import Arguments, NeedsInput
from app.tools.registry import AskModel, InvalidPlan

from . import coverage, hypotheses, rates, sales
from .semantics import AXES, MEASURES, RATIOS, glossary, metric_for
from .periods import (DOWN_WORDS, MONTH, MONTH_COMPARISON, UP_WORDS, explicit_months, follow_periods,
                      resolve_pending, resolve_periods)


class Goal(Arguments):
    mode: str
    direction: Literal["up", "down"] | None = None
    days: int | None = Field(default=None, ge=1, le=365)
    hypotheses: list[str] = Field(default_factory=list, max_length=4)
    major: bool = False
    probe: bool = False
    target: str | None = Field(default=None, pattern=MONTH)
    baseline: str | None = Field(default=None, pattern=MONTH)
    focus: list[str] = Field(default_factory=list, max_length=3)

    def check(self):
        spec = MEASURES.get(self.mode)
        if not spec:
            raise NeedsInput("该指标尚未定义，请确认指标或改用普通查询。")
        self.hypotheses = list(dict.fromkeys(self.hypotheses))
        for factor in self.hypotheses:
            if factor not in spec.factors:
                raise NeedsInput("待验证的因素与指标不匹配，请明确要检验的解释。")
            if spec.ratio:
                self.focus.append(factor.rsplit("_", 1)[0])
        if spec.ratio and not self.direction:
            raise NeedsInput("请确认比率的变化方向。")
        if self.probe and (not spec.ratio or len(set(self.focus)) > 1):
            raise NeedsInput("剔除重点组复查仅支持比率调查，请指定买家州或订单件数其中一个维度。")
        if set(self.focus) - set(spec.dimensions):
            raise NeedsInput("该指标不支持所选维度，请调整分组。")
        self.focus = list(dict.fromkeys(self.focus))


class SavedGoal(Goal):
    target: str = Field(pattern=MONTH)
    baseline: str = Field(pattern=MONTH)
    lag: int | None = Field(ge=1, le=99)
    fixed_baseline: bool = False


def schedule(scope: dict, evidence: list[dict], gaps: set[str]) -> list[dict]:
    if scope["mode"] in RATIOS:
        return rates.schedule(scope, evidence, gaps)
    return sales.schedule(scope, evidence, gaps)


def remember(scope: dict, evidence: list[dict]) -> dict:
    if scope["mode"] == "sql":
        return {}
    rows = evidence[0]["data"]["rows"]
    goal = {**scope, "target": rows[1][0], "baseline": rows[0][0]}
    goal.pop("knowledge", None)
    goal.pop("prior_period", None)
    if coverage.assess(scope["mode"], rows).blocked:
        sales_mode = scope["mode"] == "decline"
        return {"goal": goal, "metric": "goods_cents" if sales_mode else scope["mode"],
                "population": "delivered" if sales_mode else metric_for(scope).definition,
                "findings": {"window_sensitive": True, "tests": []}, "evidence_ids": [1]}
    tests = hypotheses.assess(scope, evidence)
    sources = sorted({1, *(t["source"] for t in tests)})
    checks = [{k: v for k, v in t.items() if k != "value"} for t in tests]
    if scope["mode"] in RATIOS:
        return {"goal": goal, "metric": scope["mode"], "population": metric_for(scope).definition,
                "findings": {"direction_confirmed": rates.matches(scope, rows), "tests": checks},
                "evidence_ids": sources}
    volume, price = sales.effects(rows)
    return {"goal": goal, "metric": "goods_cents", "population": "delivered",
            "findings": {"sales_down": rows[1][3] < rows[0][3], "volume_down": volume < 0,
                         "order_value_down": price < 0, "tests": checks}, "evidence_ids": sources}


PLAN = """从用户的 Olist 问题提取调查目标。只返回 JSON，不生成 SQL。历史只用于解释追问。
knowledge 仅提供业务默认口径，不能改变用户的显式范围。口径与调查模式不符时交给 sql。
""" + glossary() + """
“晚到的订单占比增加”指 late。仅问迟到单量交给 sql，不可偷换成比率。其余口径以指标定义为准。
新客指首购买家，次月留存下降指 retention、down。复购需另有明确观察天数。
比率调查必须给 direction，上升为 up，下降为 down。focus 仅含明确要求的买家州 regions、订单件数 basket。
剔除同向贡献最大的组再复查属于比率调查，按指定维度填写 focus。用户指定剔除具体州或某类订单时交给 sql。
例如 {"mode":"late","direction":"up","target":"08","baseline":null,"focus":[]}。
用户要求检验某种解释时，用 hypotheses 数组提出可核验的因素，不填写结果。其余情况留空数组。
商品额检验订单量和客单价。比率检验地区或件数的构成和组内比率。用户提出竞争解释时同时列出，不猜结论。
两个时期必须为月份。target 为调查月份，baseline 为基准月份，未明确基准时填 null 表示上个月。
题面指定固定基准时也将该月份填入 baseline。是否长期沿用由程序依据题面判断。
月份按 YYYY-MM 或 MM 输出。用户只写八月时 target="08"，程序自动查找最近有数据的同月，绝不因年份省略而澄清。
未给出比较基准时系统按上月比较，不需要向用户确认。同比为去年同月，N 个月前从目标月倒推。
销售调查 focus 列出用户明确要求检查的维度，品类 categories、新老买家 buyers、买家州 regions，否则为空数组。
例如 {"mode":"decline","target":"08","baseline":null,"focus":[]}。
缺目标月、比较方向不清或要求凭交易记录证明业务因果时返回 {"mode":"clarify"}。
普通统计、不同指标、含运费、限定区域或品类、周或季度、销售额增长、未支持的维度等不同口径，
必须返回 {"mode":"sql"} 交给常规分析。不要忽略用户筛选范围。"""


def candidate(question: str) -> bool:
    # 用调查意图触发分类，让规划器依据检索到的口径识别指标，不要求问题包含指标标准名称。
    return bool(re.search(r"为何|为什么|怎么回事|怎么会|原因|调查|诊断|归因|验证|检验|是否主要|是不是|"
                          r"怎么.{0,8}(?:变|增|降|涨|跌)|(?:分析|解释|找出).*?[跌降升涨增减低高]|"
                          r"[跌降升涨增减低高].*?(?:分析|解释)|什么导致|什么造成|谁在拉低", question))


def explicit_direction(question: str) -> str | None:
    """只补充题面明确的单一涨跌方向，否定、反问和多个方向保留澄清。"""
    text = "".join(question.split())
    if re.search("没|未|并非|不|是否|还是|吗", text):
        return None
    comparisons = MONTH_COMPARISON.findall(text)
    up = "高" in comparisons or bool(re.search(UP_WORDS, text))
    down = "低" in comparisons or bool(re.search(DOWN_WORDS, text))
    if up == down:
        return None
    return "up" if up else "down"


def dimension_axis(question: str) -> str | None:
    text = "".join(question.split()).strip("。？！?!")
    match = re.fullmatch(
        r"(?:那|那么)?(?:再|继续|请)?(?:换成|改成|改为|换个角度)?(?:按|从|看)"
        r"(.{1,8}?)(?:维度|角度)?(?:来)?(?:拆分|拆解|拆|分组|分解|分析|看看|看|比较)?(?:一下|下)?(?:呢|吧)?", text)
    return AXES.get(match[1]) if match else None


def replace_dimension(goal: dict, axis: str) -> dict:
    # 更换维度时不把上一轮的候选因素带回查询计划。
    saved = SavedGoal.model_validate(goal)
    saved.focus, saved.hypotheses, saved.major, saved.probe = [axis], [], False, False
    saved.check()
    return saved.model_dump()


PROBE = r"(?:剔除|去掉|排除)(?:同向)?(?:净)?贡献最大(?:的)?(?:那一?|这)?(?:个)?(?:买家州|州|组|分组|地区)"
RECALL = re.compile(r"^(?:请)?(?:沿用|恢复|回到|复用)(?:之前|以前|上次)(?:的)?(.{1,12}?)调查[，,。]?")
SAVED_MODES = {spec.name: mode for mode, spec in MEASURES.items()}
SAVED_MODES.update({"物流": "late", "延迟率": "late", "销售额": "decline", "销售": "decline",
                    "复购": "repurchase", "留存": "retention", "差评": "bad_review", "差评率": "bad_review"})


def recall_mode(question: str) -> str | None:
    match = RECALL.match("".join(question.split()))
    return SAVED_MODES.get(match[1]) if match else None


def follow_goal(question: str, previous: dict) -> dict | None:
    try:
        saved = SavedGoal.model_validate(previous["goal"])
        saved.check()
    except (KeyError, ValidationError):
        raise NeedsInput("保存的调查范围无效，请新建会话。") from None
    text = "".join(question.split()).strip("。？！?!")
    if "pending_goal" in previous:
        # 补充回答只修改本次暂停的调查。其他问题仍按原来的会话范围解释。
        if resolved := resolve_pending(text, previous["goal"], previous["pending_goal"]):
            return resolved
    if match := RECALL.match(text):
        if recall_mode(text) != saved.mode:
            raise NeedsInput("找不到指定的历史调查，请确认指标。")
        question = text = text[match.end():]
        if not text:
            return saved.model_dump()
    if re.fullmatch(r"(?:那|再|如果)?" + PROBE + r"(?:后|以后)?[，,]?(?:趋势还成立吗|再看看|呢)?", text):
        saved.probe = True
        if "州" in text or "地区" in text:
            saved.focus, saved.hypotheses, saved.major = ["regions"], [], False
        saved.check()
        return saved.model_dump()
    mentions = explicit_months(question)
    if mentions or "环比" in text or "同比" in text:
        # 只在时间部分与维度部分都能完整识别时合并，保留带有额外筛选的普通问题。
        for split in re.finditer("按|从", text):
            when = text[:split.start()].rstrip("，,")
            if when and (axis := dimension_axis(text[split.start():])):
                try:
                    periods = follow_periods(when, explicit_months(when), saved.model_dump())
                except NeedsInput as exc:
                    if exc.resume_scope:
                        pending = exc.resume_scope["pending_goal"]
                        exc.resume_scope["pending_goal"] = replace_dimension(pending, axis)
                    raise
                return replace_dimension(periods, axis) if periods else None
    if axis := dimension_axis(question):
        return replace_dimension(saved.model_dump(), axis)
    return follow_periods(question, mentions, saved.model_dump())


def scope_only(question: str, previous: dict) -> bool:
    # 只有可以完整还原的追问才跳过文本历史。其余情况仍由规划器核对上下文。
    try:
        return follow_goal(question, previous) is not None
    except NeedsInput as exc:
        return exc.resume_scope is not None


async def plan(question: str, history: list[dict], previous: dict, ask: AskModel, *,
               retriever: HybridSearch | None = None, catalog=None) -> dict:
    async def retrieve(text: str) -> list[dict]:
        return await retriever.search(text) if retriever else OLIST.search(text)

    recalling = RECALL.match("".join(question.split()))
    if recalling and "goal" not in previous:
        raise NeedsInput("当前会话没有匹配的调查。请确认会话和指标，或明确月份重新发起调查。")
    mentions = explicit_months(question)
    if "goal" in previous:
        follow = follow_goal(question, previous)
        if follow:
            metric = MEASURES[follow["mode"]].name
            prior = {k: previous["goal"][k] for k in ("target", "baseline", "lag")}
            sources = OLIST.ground(MEASURES[follow["mode"]].source, await retrieve(metric + "。" + question))
            return {**follow, "knowledge": sources, "prior_period": prior}
        if recalling:
            raise NeedsInput("恢复历史调查时请只调整月份、比较间隔或分组维度。")
        previous = {}
    knowledge = await retrieve(question)
    ordinary = {"mode": "sql", "question": question, "knowledge": knowledge}
    if not (candidate(question) or previous.get("mode") in MEASURES or
            (not previous and len(history) >= 2 and candidate(history[-2]["content"]) and
             re.fullmatch(r"(?:改为|换成|那)?[\d年月一二三四五六七八九十\s-]+[呢？?。]*", question))):
        return ordinary
    payload = {"question": question, "history": history, "previous": previous, "explicit_months": mentions,
               "knowledge": knowledge}
    prompt = PLAN
    if catalog is not None:
        from .dimensions import describe as describe_dimensions
        prompt += "\n候选维度（从快照实测） " + json.dumps(describe_dimensions(catalog), ensure_ascii=False)
    content = await ask([{"role": "system", "content": prompt},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}])
    try:
        goal = Goal.model_validate_json(content)
    except ValidationError:
        raise InvalidPlan from None
    if goal.mode == "sql":
        return ordinary
    if goal.mode == "clarify":
        raise NeedsInput("请明确调查月份和基准月，例如 2018 年 8 月比 7 月。订单数据只能分析变化贡献。")
    if goal.mode in RATIOS and not goal.direction:
        goal.direction = explicit_direction(question)
    if goal.mode == "late" and re.search("多少单|单量|订单数|更多订单|订单数量", question) and not re.search(
            "比例|比率|占比|率|百分比", question):
        raise NeedsInput("请确认要调查延迟订单数还是延迟订单占比，并注明月份。")
    goal.major = bool(re.search("主要|主因|一半|半数", question))
    probe = re.search(PROBE, "".join(question.split()))
    goal.probe = bool(probe)
    if probe and probe[0].endswith(("州", "地区")):
        goal.focus.append("regions")
    if not goal.probe and re.search("剔除|去掉|排除", question):
        return ordinary
    if goal.major and not goal.hypotheses and re.search("是否|是不是|验证|检验", question):
        raise NeedsInput("请明确待验证的主要因素，例如订单量、客单价、地区构成或州内比率。")
    goal.check()
    spec = MEASURES[goal.mode]
    knowledge = OLIST.ground(spec.source, knowledge)
    if spec.window:
        windows = re.findall(r"([\d一二三四五六七八九十百]+)\s*[天日]", question)
        if not windows and previous.get("mode") == goal.mode:
            goal.days = previous["days"]
        else:
            lengths = {int(w) if w.isdecimal() and len(w) <= 3 else {"九十": 90, "六十": 60, "三十": 30}.get(w)
                       for w in windows}
            if lengths != {goal.days or 90}:
                raise NeedsInput("请明确一个复购观察窗口，例如首购后 30 天内。")
            goal.days = lengths.pop()
    return {**goal.model_dump(), **resolve_periods(question, mentions, goal.target, goal.baseline),
            "knowledge": knowledge}
