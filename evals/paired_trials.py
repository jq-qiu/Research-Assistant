"""比较两组模型结果前，先验证试验条件和题目覆盖。"""

import json


def paired_trials(before, after, cases):
    trials = max((n for n, _ in before), default=0)
    expected = {(n, case.key) for n in range(1, trials + 1) for case in cases}
    if trials < 2 or set(before) != expected or set(after) != expected:
        raise ValueError("两组记录必须覆盖全部题目，至少两轮且逐题配对。")
    config = {json.dumps([r["model"], r["budget"]], sort_keys=True)
              for r in (*before.values(), *after.values())}
    if len(config) != 1:
        raise ValueError("模型或预算不一致，不能比较。")
    model, budget = json.loads(config.pop())
    return {"model": model, "budget": budget, "trials": trials, "cases": len(cases)}
