"""验证确定性聚合、引用证据和自由计算。只有 --live 才请求对话服务。"""

import argparse
import asyncio
import json
import math
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.__main__ import display
from app.models.client import ModelClient
from app.runtime.agent import Agent
from app.tools.general import GENERAL_PROMPT, general_registry
from app.tools.tabular import load_csv


ORDERS = "按区域汇总已支付销售额（单价乘以数量），再算前两名合计占全部销售额的百分比。"
DELIVERY = "对已签收运单计算平均逾期小时数。每单取实际小时减预计小时，未逾期计零，保留在分母中。"
TOP = """top = sorted(rows, key=lambda r: -r['value'])[:2]
{'selected_groups': [r['group'] for r in top]}"""
DELAY = "delay = [max(0, int(r['实际小时']) - int(r['预计小时'])) for r in rows]"
LATE = f"""{DELAY}
sum(delay) / len(rows)"""
LATE_DOCKER = f"""import pandas
import numpy as np
{DELAY}
float(np.mean(delay))"""


def replay(orders: bool, docker: bool):
    def call(index, name, **arguments):
        return {"tool_calls": [{"id": f"demo_{index}", "type": "function", "function": {
            "name": name, "arguments": json.dumps(arguments, ensure_ascii=False),
        }}]}

    model = AsyncMock()
    messages = [call(1, "profile_csv")]
    if orders:
        messages += [
            call(2, "aggregate_csv", operation="sum_product", column="单价", other="数量", group_by="区域"),
            call(3, "execute_python", source_id=1, purpose="选前两名", code=TOP.replace("value", "单价")),
            call(4, "execute_python", source_id=1, purpose="选前两名", code=TOP),
        ]
    else:
        messages.append(call(2, "execute_python", purpose="平均逾期小时数", code=LATE_DOCKER if docker else LATE))
    messages.append({"content": "计算完毕"})
    messages.append({"content": json.dumps({"decision": "approve", "evidence_ids": [1, 2] if orders else [1]})})
    model.chat.side_effect = messages
    return model


@dataclass(frozen=True)
class ShareTarget:
    metric: dict
    groups: dict[str, int]
    selected: tuple[str, ...]
    subtotal: int
    total: int
    percentage: float

    def matches(self, metric: dict) -> bool:
        actual = dict(metric)
        if actual.get("operation") == "sum_product" and actual.get("column") == self.metric.get("other"):
            actual["column"], actual["other"] = actual.get("other"), actual["column"]
        return actual == self.metric


ORDER_TARGET = ShareTarget(
    {"operation": "sum_product", "filters": {"状态": "已支付"}, "group_by": "区域", "column": "单价", "other": "数量"},
    {"华北": 181, "华东": 170, "华南": 93}, ("华北", "华东"), 351, 444, 79.054054,
)


def grade_share(target: ShareTarget, facts: list[dict], answer: str) -> str:
    """按真实引用查上游证据，允许总体合计先于分组汇总返回。"""
    groups = set()
    computed = False
    for index, fact in enumerate(facts, 1):
        values = fact["values"]
        if fact["check"] == "aggregate":
            metric = fact.get("metric", {})
            if target.matches(metric) and values == target.groups:
                groups.add(index)
            elif (metric.get("group_by") or values != {"总体": target.total}
                  or not target.matches({**metric, "group_by": target.metric["group_by"]})):
                return "分组、统计口径或合计错误"
        elif fact["check"] == "selection":
            if fact.get("source_id") not in groups or fact.get("filters") != target.metric["filters"]:
                return "选组未引用相同范围的分组汇总"
            if fact.get("top_n") != len(target.selected) or fact["selected_groups"] != list(target.selected):
                return "排名或选组错误"
            if values != {"选中合计": target.subtotal, "全部合计": target.total, "占比（%）": target.percentage}:
                return "选中合计、总体或贡献率错误"
            computed = True
        else:
            return "贡献率必须由程序根据汇总证据计算"
    if not computed or not re.search(r"(?<![\d.+-])" + re.escape(f"{target.percentage:.2f}%"), answer):
        return "缺少经过核验的排名占比"
    return ""


def grade_orders(facts: list[dict], answer: str) -> str:
    return grade_share(ORDER_TARGET, facts, answer)


# 固定样例中已签收的五单逾期分别为 3、0、2、4、0 小时。附加指标也要逐项判分。
DELIVERY_METRICS = {
    "平均逾期小时数": (1.8, {"平均逾期小时数", "平均逾期小时", "平均逾期时长", "平均逾期时长小时",
                       "avgoverduehours", "averageoverduehours", "avgdelayhours", "averagedelayhours"}),
    "已签收单数": (5, {"n", "count", "orders", "totalorders", "signedorders", "单数", "运单数", "运单数量", "总单数"}),
    "逾期单数": (3, {"overdueorders", "overduecount", "逾期单数", "逾期运单数", "逾期运单数量"}),
    "总逾期小时数": (9, {"totaloverduehours", "totaldelayhours", "总逾期小时数", "逾期小时合计", "逾期小时数合计"}),
    "逾期运单占比（%）": (3 / 5 * 100, {"逾期运单占比%", "逾期率%", "逾期占比%"}),
    "仅逾期运单均值": (9 / 3, {"逾期运单单均逾期小时数", "逾期运单平均逾期小时数"}),
}


def delivery_metric(fact: dict, label: str) -> str | None:
    key = re.sub(r"[\s_\-]", "", label.lower())
    # 只归一化本题固定的样本范围和重复单位。保留「逾期运单」这一改变分母的限定词。
    key = re.sub(r"^已签收运单中|^已签收", "", key)
    key = re.sub(r"^运单(?=平均|逾期小时)", "", key)
    if "小时" in re.sub(r"[（(]小时[）)]$", "", key):
        key = re.sub(r"[（(]小时[）)]$", "", key)
    if re.search(r"(?:数|数量)[（(]单[）)]$", key):
        key = key[:-3]
    key = re.sub(r"[（）()]", "", key).replace("％", "%")
    if key == "结果" and len(fact["values"]) == 1:
        purpose = fact.get("purpose", "")
        if (("平均" in purpose or "均值" in purpose) and "逾期" in purpose and "小时" in purpose
                and not re.search("仅逾期|只算逾期|逾期运单平均|分钟", purpose)):
            key = "平均逾期小时数"
    return next((name for name, (_, aliases) in DELIVERY_METRICS.items() if key in aliases), None)


def grade_delivery(facts: list[dict], answer: str) -> str:
    average = False
    for fact in facts:
        if fact["check"] == "aggregate":
            metric = fact.get("metric", {})
            if metric.get("group_by") or metric.get("filters") != {"状态": "已签收"}:
                return "额外统计改变了运单范围"
            # 逐列均值只能作为辅助统计，二者之差不能代替逐单截断后取平均。
            expected = {("count", None): 5, ("mean", "预计小时"): 144 / 5, ("mean", "实际小时"): 147 / 5}
            key = (metric.get("operation"), metric.get("column"))
            if key not in expected or fact["values"] != {"总体": expected[key]}:
                return "运单附加统计不符合样例"
            continue
        if (fact["check"] != "structure_only" or fact.get("source_id") is not None
                or fact.get("filters") != {"状态": "已签收"} or fact.get("input_rows") != 5):
            return "逾期计算应使用原表中全部五条已签收记录"
        for label, value in fact["values"].items():
            name = delivery_metric(fact, label)
            if name is None:
                return f"缺少指标的判分依据，需核对 {label}"
            if not math.isclose(value, DELIVERY_METRICS[name][0], rel_tol=0, abs_tol=1e-9):
                return f"{name}错误"
            average |= name == "平均逾期小时数"
    if not average or "未独立复算" not in answer or not re.search(r"(?<![\d.+-])1\.80*(?!\d)", answer):
        return "缺少平均逾期小时数或核验标记"
    return ""


async def check(model, orders: bool, live: bool, docker: bool) -> int:
    events = []

    def publish(event):
        events.append(event)
        display(event)

    name, status, question = ("orders.csv", "已支付", ORDERS) if orders else ("delivery.csv", "已签收", DELIVERY)
    print(question)
    registry = general_registry(load_csv(ROOT / "examples" / name, filters={"状态": status}), docker=docker)
    result = await Agent(model, registry, GENERAL_PROMPT).run(question, on_event=publish)
    if result.status != "completed":
        return 1
    facts = [item["data"] for item in result.evidence]
    grade = grade_orders if orders else grade_delivery
    error = grade(facts, result.answer)
    if orders and not live and not any(e.kind == "tool.failed" and "KeyError" in e.data["summary"] for e in events):
        error = "离线演示未触发列名错误与重试"
    if error:
        print(name, "验收失败，" + error + "。")
        return 1
    print(name, "验收通过。")
    return 0


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="使用已配置的对话模型，会消耗额度")
    parser.add_argument("--sandbox", choices=("monty", "docker"), default="monty", help="选择实际运行脚本的环境")
    args = parser.parse_args()
    docker = args.sandbox == "docker"
    if docker and not shutil.which("docker"):
        parser.error("未找到 Docker 客户端，无法验收容器环境。")
    if args.live:
        async with ModelClient() as model:
            results = [await check(model, orders, True, docker) for orders in (True, False)]
            return max(results)
    print("离线演示，模型回复为预设消息。实际运行聚合、沙箱与核验程序。")
    results = [await check(replay(orders, docker), orders, False, docker) for orders in (True, False)]
    return max(results)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
