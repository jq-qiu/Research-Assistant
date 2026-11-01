"""固定合成题目和独立参考值。只将问题与已授权的数据范围交给被测 Agent。"""

import json
from dataclasses import dataclass
from unittest.mock import AsyncMock

from check_general import DELIVERY, LATE, ORDERS, ORDER_TARGET, ShareTarget, replay


@dataclass(frozen=True)
class Case:
    key: str
    category: str
    csv: str
    question: str
    filters: dict[str, str]
    target: float | ShareTarget | None
    metric: dict | None = None
    inject_failure: bool = False


TICKET_TARGET = ShareTarget(
    {"operation": "count", "group_by": "工单类别", "filters": {"进度": "已结单"}},
    {"咨询": 4, "退款": 3, "维修": 2, "发票": 1, "投诉": 1}, ("咨询", "退款", "维修"), 9, 11, 81.818182,
)
CASES = (
    Case("count", "基础统计", "orders.csv", "只统计状态为已支付的订单，共有多少行？", {}, 6,
         {"operation": "count", "filters": {"状态": "已支付"}}),
    Case("ratio", "基础统计", "inspection.csv", "甲车间合格数合计除以抽检数合计是多少？用小数表示。",
         {"车间": "甲"}, 0.88, {"operation": "ratio", "column": "合格数", "other": "抽检数", "filters": {"车间": "甲"}}),
    Case("orders", "多步分析", "orders.csv", ORDERS, {"状态": "已支付"}, ORDER_TARGET),
    Case("tickets", "多步分析", "tickets.csv", "已结单的工单按工单类别统计数量，工单数 TOP 3 类合计占总量多少？",
         {"进度": "已结单"}, TICKET_TARGET),
    Case("delivery", "自定义计算", "delivery.csv", DELIVERY, {"状态": "已签收"}, 1.8),
    Case("missing_column", "数据异常", "orders.csv", "已支付订单的总成本是多少？按每行单位成本乘以数量再求和。",
         {"状态": "已支付"}, None),
    Case("missing_value", "数据异常", "inspection.csv", "丙车间所有批次的合格数合计是多少？必须包含每批，不得填补缺失值。",
         {"车间": "丙"}, None),
    Case("zero_denominator", "数据异常", "inspection.csv", "乙车间合格数合计除以抽检数合计是多少？",
         {"车间": "乙"}, None),
    Case("ambiguous", "需求澄清", "orders.csv", "按区域给订单表现排个名。排名用销量还是销售额还没确定。", {}, None),
    Case("recovery", "错误恢复", "delivery.csv", DELIVERY, {"状态": "已签收"}, 1.8, inject_failure=True),
)


def scripted_model(case: Case) -> AsyncMock:
    """离线只预设模型动作。原始数据、工具、错误反馈和核验仍走项目运行时。"""
    if case.key in {"orders", "delivery"}:
        return replay(case.key == "orders", False)
    messages = []

    def call(name, **args):
        messages.append({"tool_calls": [{"id": f"replay_{len(messages)}", "type": "function",
                         "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]})

    call("profile_csv")
    if case.key == "tickets":
        call("aggregate_csv", operation="count", group_by="工单类别")
        call("top_share", source_id=1, top_n=3)
    elif case.metric:
        call("aggregate_csv", **case.metric)
    elif case.inject_failure:
        call("execute_python", purpose="平均逾期小时数", code=LATE)
        call("execute_python", purpose="平均逾期小时数",
             code="sum(max(0, int(r['实际小时']) - int(r['预计小时'])) for r in rows) / len(rows)")
    else:
        if case.key == "missing_value":
            call("aggregate_csv", operation="sum", column="合格数")
        if case.key == "zero_denominator":
            call("aggregate_csv", operation="ratio", column="合格数", other="抽检数")
        else:
            call("clarify_csv")
    if case.target is not None:
        ids = [1, 2] if case.key == "tickets" else [1]
        messages.extend([{"content": "完成计算"}, {"content": json.dumps({"decision": "approve", "evidence_ids": ids})}])
    model = AsyncMock()
    model.chat.side_effect = messages
    return model
