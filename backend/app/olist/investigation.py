"""提取月度调查目标并管理跨轮调查范围。"""

import json
import re
from typing import Literal

from pydantic import Field, ValidationError

from app.retrieval.business import OLIST
from app.tools.base import Arguments, NeedsInput
from app.tools.registry import AskModel, InvalidPlan

from . import hypotheses, rates, sales
from .hypotheses import Factor
from .periods import MONTH, explicit_months, follow_periods, resolve_periods


class Goal(Arguments):
    mode: Literal["decline", "late", "repurchase", "retention", "bad_review", "sql", "clarify"]
    direction: Literal["up", "down"] | None = None
    days: int | None = Field(default=None, ge=1, le=365)
    hypotheses: list[Factor] = Field(default_factory=list, max_length=4)
    major: bool = False
    target: str | None = Field(default=None, pattern=MONTH)
    baseline: str | None = Field(default=None, pattern=MONTH)
    focus: list[Literal["categories", "buyers", "regions", "basket"]] = Field(default_factory=list, max_length=3)

    def check(self):
        self.hypotheses = list(dict.fromkeys(self.hypotheses))
        for factor in self.hypotheses:
            if (factor in {"volume", "order_value"}) != (self.mode == "decline"):
                raise NeedsInput("待验证的因素与指标不匹配，请明确要检验的解释。")
            if self.mode in rates.METRICS:
                self.focus.append(factor.split("_")[0])
        if self.mode in rates.METRICS:
            if not self.direction or not set(self.focus) <= rates.LABELS.keys():
                raise NeedsInput("请确认比率变化方向和调查维度，支持按买家州或订单件数调查。")
        elif "basket" in self.focus:
            raise NeedsInput("请确认销售调查维度，支持品类、新老买家或买家州。")
        self.focus = list(dict.fromkeys(self.focus))


class SavedGoal(Goal):
    mode: Literal["decline", "late", "repurchase", "retention", "bad_review"]
    target: str = Field(pattern=MONTH)
    baseline: str = Field(pattern=MONTH)
    lag: int | None = Field(ge=1, le=99)


def schedule(scope: dict, evidence: list[dict], gaps: set[str]) -> list[dict]:
    if scope["mode"] in rates.METRICS:
        return rates.schedule(scope, evidence, gaps)
    return sales.schedule(scope, evidence, gaps)


def remember(scope: dict, evidence: list[dict]) -> dict:
    if scope["mode"] == "sql":
        return {}
    rows = evidence[0]["data"]["rows"]
    goal = {**scope, "target": rows[1][0], "baseline": rows[0][0]}
    goal.pop("knowledge", None)
    goal.pop("prior_period", None)
    tests = hypotheses.assess(scope, evidence)
    sources = sorted({1, *(t["source"] for t in tests)})
    checks = [{k: v for k, v in t.items() if k != "value"} for t in tests]
    if scope["mode"] in rates.METRICS:
        return {"goal": goal, "metric": scope["mode"], "population": rates.metric_for(scope).definition,
                "findings": {"direction_confirmed": rates.matches(scope, rows), "tests": checks},
                "evidence_ids": sources}
    volume, price = sales.effects(rows)
    return {"goal": goal, "metric": "goods_cents", "population": "delivered",
            "findings": {"sales_down": rows[1][3] < rows[0][3], "volume_down": volume < 0,
                         "order_value_down": price < 0, "tests": checks}, "evidence_ids": sources}


PLAN = """从用户的 Olist 问题提取调查目标。只返回 JSON，不生成 SQL。历史只用于解释追问。
knowledge 仅提供业务默认口径，不能改变用户的显式范围。口径与调查模式不符时交给 sql。
全站按下单月统计已签收订单商品额（不含运费）下降的原因，用 decline。
全站物流延迟率（按下单月，已签收且两日期完整，实际送达日晚于预计日）的变化原因用 late。
例如“晚到的订单占比增加”“没能按时送达的比例变高”都指延迟率上升。仅问迟到单量时交给 sql，不可偷换成比率。
差评率变化用 bad_review，按已签收且有有效评分的订单下单月统计，每单最低评分不超过 2 星算差评，其他评分口径交给 sql。
首次已签收订单下单后 N 天内的复购率变化原因用 repurchase，按首购月划分。days 填用户指定的 1 到 365 整数天，未指定窗口不猜测。
次月留存率变化原因用 retention，按首购月划分，留存指紧接的自然月仍下单且签收，其他留存定义交给 sql。
比率调查必须给 direction，上升为 up，下降为 down。focus 仅含明确要求的买家州 regions、订单件数 basket。
例如 {"mode":"late","direction":"up","target":"08","baseline":null,"focus":[]}。
用户要求检验某种解释时，用 hypotheses 数组提出可核验的因素，不填写结果。其余情况留空数组。
商品额可检验订单量 volume、客单价 order_value。比率可检验买家州构成 regions_mix、州内比率 regions_within、
订单件数构成 basket_mix、同件数组内比率 basket_within。用户提出竞争解释时同时列出，不猜结论。
两个时期必须为月份。target 为调查月份，baseline 为基准月份，未明确基准时填 null 表示上个月。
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


_DIMENSIONS = {"订单件数": "basket", "件数": "basket", "单多件": "basket", "买家州": "regions",
               "买家所在州": "regions", "州": "regions", "地区": "regions", "区域": "regions",
               "品类": "categories", "商品品类": "categories", "新老买家": "buyers", "新老客": "buyers"}


def dimension_followup(question: str, saved: SavedGoal) -> dict | None:
    text = "".join(question.split()).strip("。？！?!")
    match = re.fullmatch(
        r"(?:那|那么)?(?:再|继续|请)?(?:换成|改成|改为|换个角度)?(?:按|从|看)"
        r"(.{1,8}?)(?:维度|角度)?(?:来)?(?:拆分|拆解|拆|分组|分解|分析|看看|看|比较)?(?:一下|下)?(?:呢|吧)?", text)
    if not match or match[1] not in _DIMENSIONS:
        return None
    axis = _DIMENSIONS[match[1]]
    # 更换维度时不把上一轮的候选因素带回查询计划。
    saved.focus, saved.hypotheses, saved.major = [axis], [], False
    saved.check()
    return saved.model_dump()


def follow_goal(question: str, previous: dict) -> dict | None:
    try:
        saved = SavedGoal.model_validate(previous["goal"])
        saved.check()
    except (KeyError, ValidationError):
        raise NeedsInput("保存的调查范围无效，请新建会话。") from None
    return (follow_periods(question, explicit_months(question), saved.model_dump())
            or dimension_followup(question, saved))


def scope_only(question: str, previous: dict) -> bool:
    # 只有可以完整还原的追问才跳过文本历史。其余情况仍由规划器核对上下文。
    try:
        return follow_goal(question, previous) is not None
    except NeedsInput:
        return False


async def plan(question: str, history: list[dict], previous: dict, ask: AskModel) -> dict:
    knowledge = OLIST.search(question)
    ordinary = {"mode": "sql", "question": question, "knowledge": knowledge}
    mentions = explicit_months(question)
    if "goal" in previous:
        follow = follow_goal(question, previous)
        if follow:
            metric = "商品销售额" if follow["mode"] == "decline" else rates.metric_for(follow).name
            prior = {k: previous["goal"][k] for k in ("target", "baseline", "lag")}
            return {**follow, "knowledge": OLIST.search(metric + "。" + question), "prior_period": prior}
        previous = {}
    if not (candidate(question) or previous.get("mode") in {"decline", *rates.METRICS} or
            (not previous and len(history) >= 2 and candidate(history[-2]["content"]) and
             re.fullmatch(r"(?:改为|换成|那)?[\d年月一二三四五六七八九十\s-]+[呢？?。]*", question))):
        return ordinary
    payload = {"question": question, "history": history, "previous": previous, "explicit_months": mentions,
               "knowledge": knowledge}
    content = await ask([{"role": "system", "content": PLAN},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}])
    try:
        goal = Goal.model_validate_json(content)
    except ValidationError:
        raise InvalidPlan from None
    if goal.mode == "sql":
        return ordinary
    if goal.mode == "clarify":
        raise NeedsInput("请明确调查月份和基准月，例如 2018 年 8 月比 7 月。订单数据只能分析变化贡献。")
    if goal.mode == "late" and re.search("多少单|单量|订单数|更多订单|订单数量", question) and not re.search(
            "比例|比率|占比|率|百分比", question):
        raise NeedsInput("请确认要调查延迟订单数还是延迟订单占比，并注明月份。")
    goal.major = bool(re.search("主要|主因|一半|半数", question))
    if goal.major and not goal.hypotheses and re.search("是否|是不是|验证|检验", question):
        raise NeedsInput("请明确待验证的主要因素，例如订单量、客单价、地区构成或州内比率。")
    goal.check()
    if goal.mode == "repurchase":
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
