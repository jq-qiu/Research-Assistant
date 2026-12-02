"""开发样例之外的首轮迁移测试。固定问题、独立对账，运行会调用真实模型。"""

import asyncio
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

from app.models.client import ModelClient
from app.olist.agent import PROMPT, olist_registry
from app.olist.catalog import load_catalog
from app.runtime.agent import Agent
from app.tools.general import GENERAL_PROMPT, general_registry
from app.tools.tabular import load_csv
from evals.monthly_grading import report_error


# 预期值从独立的原表查询冻结。不同于线上窗口函数，用每人最早下单时间关联全历史。
CASES = [
    ("差评", "调查 2018 年 4 月差评订单率走低的原因，按订单件数分解。",
     [["2018-03", 6948, 1472, 1], ["2018-04", 6752, 797, 1]]),
    ("窗口", "为何 2018 年五月首购的用户，45 天复购率比三月低？",
     [["2018-03", 6774, 99, 1], ["2018-05", 6506, 72, 1]]),
    ("跨表", "2018年3月至5月（含）下单且已签收、买家州为 PR 的订单，按顺序给出去重买家数与订单数，全期合计一行。",
     [[1046, 1058]]),
    ("新表比率", "按站区给出实充度数合计除以占用分钟合计的小数值，只计已结算记录。", {"南": 0.6, "北": 0.25}),
    ("新表乘积", "已结算的电费合计多少元？按各行实充度数乘每度单价再求和。", {"总体": 94}),
    ("缺列", "按充电枪编号统计实充度数的合计。", None),
]


def passes(label, result, expected):
    if expected is None:
        return result.status == "needs_input" and not result.evidence
    if result.status != "completed" or not result.evidence:
        return False
    if isinstance(expected, dict):
        return any(item["data"].get("values") == expected and f"[{i}]" in result.answer
                   for i, item in enumerate(result.evidence, 1))
    if label == "跨表":
        return result.evidence[-1]["data"].get("rows") == expected and f"[{len(result.evidence)}]" in result.answer
    if len(result.evidence) < 2:
        return False
    if label == "差评":
        return ("按订单件数分解" in result.answer
                and not report_error(result, "bad_review", expected, direction="down"))
    return not report_error(result, "repurchase", expected, direction="down", days=45)


async def run():
    with TemporaryDirectory() as directory:
        path = Path(directory) / "charging.csv"
        path.write_text("站区,结算标识,实充度数,占用分钟,每度单价\n"
                        "南,已结算,10,10,2\n南,已结算,50,90,1\n北,已结算,12,48,2\n北,撤销,90,100,3\n",
                        encoding="utf-8")
        count = 0
        async with ModelClient() as model:
            olist = Agent(model, olist_registry(load_catalog()), PROMPT)
            csv = Agent(model, general_registry(load_csv(path)), GENERAL_PROMPT)
            for label, question, expected in CASES:
                start = monotonic()
                result = await (olist if isinstance(expected, list) else csv).run(question)
                passed = passes(label, result, expected)
                count += passed
                print(label, "通过" if passed else "未通过", result.status, result.calls,
                      result.usage.prompt_tokens, round(monotonic() - start, 2),
                      "" if passed else result.answer[:130], flush=True)
        print(f"{count}/{len(CASES)} 通过")
        return int(count != len(CASES))


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
