"""只为固定的访客转化样例提供离线决策，所有统计和报告仍由真实工具生成。"""

import json


class OfflineDemo:
    async def chat(self, messages: list[dict], *, json_output: bool, **kwargs) -> dict:
        months = ["2026-06", "2026-07"]
        if json_output:
            return {"content": json.dumps({"mode": "attribution", "months": months})}

        # 根据历史工具回复定位下一步，恢复检查点时无需额外保存演示进度。
        index = sum(message["role"] == "tool" for message in messages)
        operations = ["calculate_conversion_rate", "group_by_analysis", "decompose_metrics"]
        if index >= len(operations):
            return {"content": "计算完毕，请核对结果。"}
        arguments = {} if index == 0 else {"baseline_month": months[0], "comparison_month": months[1]}
        return {"tool_calls": [{
            "id": f"demo_{index}", "type": "function",
            "function": {"name": operations[index], "arguments": json.dumps(arguments)},
        }]}
