"""模型提名待验证因素，程序根据本轮已经对账的贡献计算判定。"""

from dataclasses import replace
from typing import Literal

from app.tools.registry import Review

from . import rates, sales
from .report import money


type Factor = Literal["volume", "order_value", "regions_mix", "regions_within", "basket_mix", "basket_within"]
NAMES = {"volume": "订单量", "order_value": "客单价", "regions_mix": "买家州构成",
         "regions_within": "州内比率", "basket_mix": "订单件数构成", "basket_within": "同件数组内比率"}
STATUS = {"supported": "支持", "opposed": "方向相反", "minor": "贡献未达一半",
          "neutral": "没有贡献", "premise_failed": "变化前提不成立，未检验"}


def assess(scope: dict, evidence: list[dict]) -> list[dict]:
    """仅供完成口径和分组合计核验后使用，不接受模型给出的数值或结论。"""
    if not scope.get("hypotheses"):
        return []
    rows = evidence[0]["data"]["rows"]
    effects = {}
    if scope["mode"] == "decline":
        delta = rows[1][3] - rows[0][3]
        confirmed = delta < 0
        volume, value = sales.effects(rows)
        effects = {"volume": (volume, 1), "order_value": (value, 1)}
    else:
        delta = rates.rate(rows[1]) - rates.rate(rows[0])
        confirmed = rates.matches(scope, rows)
        if confirmed:
            for step in rates.schedule(scope, evidence, set())[1:-1]:
                i, = step["evidence_ids"]
                parts = rates.components(rows, evidence[i-1]["data"]["rows"])
                for suffix, column in (("mix", 1), ("within", 2)):
                    effects[f"{step['id']}_{suffix}"] = (sum(p[column] for p in parts), i)
    results = []
    for factor in scope["hypotheses"]:
        if not confirmed:
            results.append({"factor": factor, "status": "premise_failed", "source": 1})
            continue
        effect, source = effects[factor]
        if not effect:
            status = "neutral"
        elif effect * delta < 0:
            status = "opposed"
        elif scope.get("major") and 2 * abs(effect) < abs(delta):
            status = "minor"
        else:
            status = "supported"
        results.append({"factor": factor, "status": status, "source": source,
                        "value": money(effect, True) if scope["mode"] == "decline" else rates.points(effect)})
    return results


def explain(scope: dict, evidence: list[dict], review: Review) -> Review:
    if not review.answer or not scope.get("hypotheses"):
        return review
    tests = assess(scope, evidence)
    rule = "与净变化同向且贡献至少达到净变化的一半" if scope.get("major") else "贡献与净变化同向"
    lines = [review.answer, "", f"假设核验（判据为{rule}）"]
    for test in tests:
        amount = "，贡献 " + test["value"] if "value" in test else ""
        lines.append(f"{NAMES[test['factor']]} — {STATUS[test['status']]}{amount} [{test['source']}]")
    return replace(review, answer="\n".join(lines))
