"""提取月度调查目标并管理跨轮调查范围。"""

import json
import re
from typing import Literal

from pydantic import Field, ValidationError

from app.planner.periods import month_mentions
from app.tools.base import Arguments, NeedsInput
from app.tools.registry import AskModel, InvalidPlan

from . import sales
from .periods import MONTH, follow_periods, resolve_periods


class Goal(Arguments):
    mode: Literal["decline", "sql", "clarify"]
    target: str | None = Field(default=None, pattern=MONTH)
    baseline: str | None = Field(default=None, pattern=MONTH)
    focus: list[Literal["categories", "buyers", "regions"]] = Field(default_factory=list, max_length=3)


class SavedGoal(Goal):
    mode: Literal["decline"]
    target: str = Field(pattern=MONTH)
    baseline: str = Field(pattern=MONTH)
    lag: int | None = Field(ge=1, le=99)


def remember(scope: dict, evidence: list[dict]) -> dict:
    if scope["mode"] != "decline":
        return {}
    rows = evidence[0]["data"]["rows"]
    goal = {**scope, "target": rows[1][0], "baseline": rows[0][0]}
    volume, price = sales.effects(rows)
    return {"goal": goal, "metric": "goods_cents", "population": "delivered",
            "findings": {"sales_down": rows[1][3] < rows[0][3], "volume_down": volume < 0,
                         "order_value_down": price < 0}, "evidence_ids": [1]}


PLAN = """从用户的 Olist 问题提取调查目标。只返回 JSON，不生成 SQL。历史只用于解释追问。
全站按下单月统计已签收订单商品额（不含运费）下降的原因，用 decline。
两个时期必须为月份。target 为调查月份，baseline 为基准月份，未明确基准时填 null 表示上个月。
月份按 YYYY-MM 或 MM 输出。用户只写八月时 target="08"，程序自动查找最近有数据的同月，绝不因年份省略而澄清。
未给出比较基准时系统按上月比较，不需要向用户确认。同比为去年同月，N 个月前从目标月倒推。
focus 列出用户明确要求检查的维度，品类 categories、新老买家 buyers、买家州 regions，否则为空数组。
例如 {"mode":"decline","target":"08","baseline":null,"focus":[]}。
缺目标月、比较方向不清或要求凭交易记录证明业务因果时返回 {"mode":"clarify"}。
普通统计、不同指标、含运费、限定区域或品类、周或季度、增长分析、要求仅看某维度等不同口径，
必须返回 {"mode":"sql"} 交给常规分析。不要忽略用户筛选范围。"""


def candidate(question: str) -> bool:
    return bool(re.search(r"销售额|商品额|成交额|营收|GMV", question, re.I)
                and re.search(r"为何|为什么|怎么回事|怎么会|原因|调查|诊断|归因|找出|分析.*[跌降]|[跌降].*分析", question))


async def plan(question: str, history: list[dict], previous: dict, ask: AskModel) -> dict:
    ordinary = {"mode": "sql", "question": question}
    mentions = month_mentions(question)
    if "goal" in previous:
        try:
            saved = SavedGoal.model_validate(previous["goal"]).model_dump()
        except ValidationError:
            raise NeedsInput("保存的调查范围无效，请新建会话。") from None
        follow = follow_periods(question, mentions, saved)
        if follow:
            return follow
        previous = {}
    if not (candidate(question) or previous.get("mode") == "decline" or
            (not previous and len(history) >= 2 and candidate(history[-2]["content"]) and
             re.fullmatch(r"(?:改为|换成|那)?[\d年月一二三四五六七八九十\s-]+[呢？?。]*", question))):
        return ordinary
    payload = {"question": question, "history": history, "previous": previous, "explicit_months": mentions}
    content = await ask([{"role": "system", "content": PLAN},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}])
    try:
        goal = Goal.model_validate_json(content)
    except ValidationError:
        raise InvalidPlan from None
    if goal.mode == "sql":
        return ordinary
    if goal.mode == "clarify":
        raise NeedsInput("请明确调查月份和基准月，例如 2018 年 8 月比 7 月。订单数据只能分析变化贡献。")
    return {**goal.model_dump(), **resolve_periods(question, mentions, goal.target, goal.baseline)}
