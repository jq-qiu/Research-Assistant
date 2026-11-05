"""真实桥接的三条验收路径。只传入合成表和问题，调用会消耗对话模型额度。"""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = [
    ("单月查询", "segments.csv", "只查 2026 年 7 月的整体转化率，给我分子和分母。"),
    ("变化归因", "segments.csv", "为什么 7 月整体转化率相较 6 月下降了？是新访客表现变差了吗？请用数据验证。"),
    ("缺少分母", "missing_visits.csv", "7 月整体转化率是多少？"),
]


def check(name: str, filename: str, question: str) -> bool:
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "app", "--jsonl",
         "--csv", str(ROOT / "examples" / filename), question],
        cwd=ROOT / "backend", capture_output=True, text=True, encoding="utf-8", timeout=150,
    )
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    if not events:
        print(f"{name} 没有收到运行事件，退出码 {proc.returncode}")
        return False
    tools = [e["data"]["name"] for e in events if e["kind"] == "tool.succeeded"]
    last = events[-1]
    answer = last["data"].get("answer", "")
    print(f"{name}  {last['kind']}  {last['elapsed_ms']}ms  完成顺序  {' → '.join(tools) or '无成功调用'}")
    if name == "缺少分母":
        return (proc.returncode == 2 and last["kind"] == "run.needs_input"
                and "visits" in answer and not tools and "%" not in answer)
    if proc.returncode != 0 or last["kind"] != "run.completed":
        print("停止原因", last["data"].get("reason"))
        return False
    # 这里只检查关键数值和路径，完整解释与因果边界仍需人工审阅。
    numbers = {float(v) for v in re.findall(r"[0-9]+(?:\.[0-9]+)?", answer.replace(",", ""))}
    if name == "单月查询":
        return ("calculate_conversion_rate" in tools
                and set(tools) <= {"profile_dataset", "calculate_conversion_rate"}
                and {4.6, 460, 10000} <= numbers)
    return ({"group_by_analysis", "decompose_metrics"} <= set(tools)
            and {8.4, 4.6, 3.8, 4.8} <= numbers)


if __name__ == "__main__":
    passed = 0
    for case in CASES:
        try:
            ok = check(*case)
        except (subprocess.TimeoutExpired, json.JSONDecodeError):
            ok = False
        if ok:
            passed += 1
        else:
            print(f"未通过，请检查 {case[0]} 的事件和最后回答")
    print(f"真实模型验收通过 {passed}/{len(CASES)}")
    raise SystemExit(0 if passed == len(CASES) else 1)
