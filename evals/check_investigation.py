"""用 Olist 商品明细核对两期大盘、最差品类、调查分支和证据来源。"""

import argparse
import asyncio
from contextlib import AsyncExitStack
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

from app.models.client import ModelClient
from app.olist.agent import PROMPT, execute_sql, olist_registry
from app.olist.catalog import load_catalog
from app.olist.sales import EXAMPLE
from app.runtime.agent import Agent
from evals.monthly_grading import report_error


CASES = {
    "august": (EXAMPLE, "08", "2018-07", "2018-08", "price_drop"),
    "june": ("为什么 2018 年 6 月销售额下降？", "2018-06", "2018-05", "2018-06", "both_drop"),
    "growth": ("帮我分析 2017 年 8 月销售额下跌的原因", "2017-08", "2017-07", "2017-08", None),
}


def check(catalog, key, result, events):
    if result.status != "completed":
        return [result.reason]
    _, _, first, last, direction = CASES[key]
    # 参考查询使用原始明细，避免与线上按整单预聚合的路径共用同一组结果。
    reference = execute_sql(catalog, f"""
        SELECT substr(order_purchase_timestamp,1,7) AS m, COUNT(DISTINCT order_id) AS n,
               SUM(price_cents) AS cents, COUNT(*) AS units
        FROM orders JOIN order_items USING(order_id)
        WHERE order_status='delivered' AND substr(order_purchase_timestamp,1,7) IN ('{first}','{last}')
        GROUP BY m ORDER BY m""")["rows"]
    facts = [item["data"] for item in result.evidence]
    revisions = [e.data["code"] for e in events if e.kind == "plan.revised"]
    sources = [e.data["fact_sources"] for e in events if e.kind == "verification.passed"]
    errors = []
    expected_rows = [[m, n, n, amount, count] for m, n, amount, count in reference]
    if error := report_error(result, "decline", expected_rows):
        errors.append(error)
    if sources != [tuple((i,) for i in range(1, len(facts)+1))]:
        errors.append("报告与引用不一致")
    if direction is None:
        if revisions or len(facts) != 1 or "未出现销售额下降" not in result.answer:
            errors.append("未纠正下跌假设")
    elif not revisions or direction not in revisions or len(facts) < 2:
        errors.append("未按证据下钻")
    if key == "august":
        expected = {"products", "customers", "orders", "order_items"}
        if not expected.issubset({name for fact in facts for name in fact["tables"]}):
            errors.append("缺少业务表")
        if len(facts) != 5 or facts[-1]["rows"] != [["relogios_presentes", 521, 411, 9516479, 6976706]]:
            errors.append("重点品类明细错误")
        if not all(value in result.answer for value in ("+27,057.49", "-56,434.31", "-29,376.82",
                                                        "新买家", "20,755.16", "25,397.73")):
            errors.append("分解或交叉检查缺失")
    return errors


async def run(args):
    catalog = load_catalog()
    report = {"version": catalog.version, "mode": "live" if args.live else "scripted", "results": []}
    async with AsyncExitStack() as stack:
        if args.live:
            model = await stack.enter_async_context(ModelClient())
            report["model"] = model.chat_model
        for key in args.case or CASES:
            question, target, *_ = CASES[key]
            if not args.live:
                model = AsyncMock()
                model.chat.side_effect = [
                    {"content": json.dumps({"mode": "decline", "target": target})},
                    {"content": '{"decision":"approve","feedback":""}'},
                ]
            events = []
            result = await Agent(model, olist_registry(catalog), PROMPT).run(question, on_event=events.append)
            issues = check(catalog, key, result, events)
            record = {"case": key, "passed": not issues, "issues": issues, "answer": result.answer,
                      "revisions": [e.data["code"] for e in events if e.kind == "plan.revised"],
                      "calls": result.calls, "turns": result.turns, "tokens": result.usage.total_tokens,
                      "elapsed_ms": events[-1].elapsed_ms}
            report["results"].append(record)
            print(key, issues or "通过", record["revisions"], result.calls, "次查询", flush=True)
    if args.out:
        with args.out.open("x", encoding="utf-8") as out:
            json.dump(report, out, ensure_ascii=False, indent=2)
    return int(any(not r["passed"] for r in report["results"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="使用真实模型，会消耗额度")
    parser.add_argument("--case", action="append", choices=CASES)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out and (args.out.exists() or not args.out.parent.is_dir()):
        parser.error("请选择可用的新输出路径")
    sys.exit(asyncio.run(run(args)))
