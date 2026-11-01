"""校验 Olist 参考 SQL，或让真实 Agent 独立答题后对照冻结的结果集。"""

import argparse
import asyncio
from contextlib import AsyncExitStack
from datetime import UTC, datetime
import json
from pathlib import Path
import sys
from time import monotonic

from olist_sql import SQL

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.models.client import ModelClient
from app.olist.agent import PROMPT, execute_sql, olist_registry
from app.olist.amounts import amount_problem
from app.olist.catalog import load_catalog
from app.olist.questions import QUESTIONS
from app.runtime.agent import Agent
from app.tools.base import ToolError


# 用原始 CSV 独立复算后冻结。答案、样例行和参考 SQL 均不进入模型请求。
EXPECTED = {
    "sales": [["2018-07", 6159, 867953.46, 140.92], ["2018-08", 6351, 838576.64, 132.04]],
    "drivers": [["relogios_presentes", 95164.79, 69767.06, -25397.73],
                ["ferramentas_jardim", 25639.88, 16314.70, -9325.18],
                ["telefonia_fixa", 9319.39, 2724.17, -6595.22]],
    "returns": [["新买家", 6144, 6180, 820059.08], ["老买家", 166, 171, 18517.56]],
    "repurchase": [[19904, 408, 2.05]],
    "delay": [["未迟到", 89443, 8324, 9.31], ["迟到", 6381, 3986, 62.47]],
    "regions": [["CE", 1279, 176, 13.76], ["BA", 3256, 396, 12.16], ["RJ", 12350, 1495, 12.11]],
    "shipping": [["同州", 39866, 536174.09, 4134304.67, 12.97], ["跨州", 70331, 1662101.55, 9087193.44, 18.29]],
    "fanout": [[275, 66851.12, 166754.47]],
    "balance": [[96477, 569, 3233.00]],
    "installments": [["一次付清", 23113, 100.37, 7.51], ["多期", 48728, 195.89, 11.08]],
}

FORMAT = {
    "sales": "月份 YYYY-MM、订单数、商品额、客单价",
    "drivers": "品类、7 月金额、8 月金额、差值",
    "returns": "组别（新买家或老买家）、买家数、订单数、商品额",
    "repurchase": "首购买家数、复购买家数、复购率",
    "delay": "组别（未迟到或迟到）、订单数、差评单数、差评率",
    "regions": "州、订单数、迟到单数、迟到率",
    "shipping": "组别（同州或跨州）、件数、运费、商品额、运费占比",
    "fanout": "订单数、实际支付额、重复计算的支付额",
    "balance": "对账订单数、不一致订单数、绝对差额之和",
    "installments": "组别（一次付清或多期）、订单数、平均支付额、多件订单占比",
}


def matches(key: str, rows: list) -> bool:
    expected = EXPECTED[key]
    if key in {"returns", "delay", "shipping", "installments"}:
        rows = sorted(rows, key=lambda row: str(row[0]))
    return rows == expected


async def run(args) -> int:
    catalog = load_catalog()
    cases = args.case or list(QUESTIONS)
    report = {"mode": "live" if args.live else "reference", "version": catalog.version,
              "timestamp": datetime.now(UTC).isoformat(), "results": []}
    async with AsyncExitStack() as stack:
        if args.live:
            model = await stack.enter_async_context(ModelClient())
            report["model"] = model.chat_model
        for key in cases:
            start = monotonic()
            record = {"case": key, "rows": []}
            if args.live:
                agent = Agent(model, olist_registry(catalog), PROMPT)
                question = QUESTIONS[key][1] + " 只按以下列序返回结果，数值不加单位，" + FORMAT[key] + "。"
                result = await agent.run(question)
                record.update(status=result.status, reason=result.reason, calls=result.calls,
                              turns=result.turns, tokens=result.usage.total_tokens)
                if result.status == "completed" and result.evidence:
                    record.update(result.evidence[-1]["data"])
            else:
                try:
                    record.update(execute_sql(catalog, SQL[key].strip()))
                    if error := amount_problem(record):
                        record["error"] = error
                except ToolError as exc:
                    record["error"] = str(exc)
            record["elapsed_ms"] = round(1000 * (monotonic() - start))
            record["passed"] = not record.get("error") and matches(key, record["rows"])
            report["results"].append(record)
            print(key, "通过" if record["passed"] else "未通过", record.get("error", record.get("reason", "")),
                  record["rows"], flush=True)
    passed = sum(r["passed"] for r in report["results"])
    print("真实模型" if args.live else "参考 SQL", f"{passed}/{len(cases)}")
    if args.out:
        with args.out.open("x", encoding="utf-8") as out:
            json.dump(report, out, ensure_ascii=False, indent=2)
    return int(passed != len(cases))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=QUESTIONS)
    parser.add_argument("--live", action="store_true", help="通过本机模型服务答题，会消耗额度")
    parser.add_argument("--out", type=Path, help="新建 JSON 文件，记录查询及计算结果")
    args = parser.parse_args()
    if args.out and (args.out.exists() or not args.out.parent.is_dir()):
        parser.error("请指定现有目录下未占用的输出文件名")
    try:
        sys.exit(asyncio.run(run(args)))
    except ValueError as exc:
        parser.error(str(exc))
