"""固定模型的规划回复，供运行时和业务测试独立指定目标。"""

import json


def goal(mode="overall", months=None):
    if months is None:
        months = ["2026-07"] if mode == "overall" else ["2026-06", "2026-07"]
    return {"content": json.dumps({"mode": mode, "months": months})}
