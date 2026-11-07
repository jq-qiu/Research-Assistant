"""命令行运行一次基于真实模型的转化率分析任务。"""

import argparse
import asyncio
import csv
import json
import sys
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path

from app.memory.session import Session
from app.models.client import ModelClient
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.runtime.events import Event
from app.runtime.trace import write_trace
from app.tools.analysis import load_table
from app.tools.data_tools import SYSTEM_PROMPT, data_registry


SESSION_DB = Path(__file__).resolve().parents[2] / ".insightagent" / "sessions.sqlite3"
CHECKPOINT_DIR = SESSION_DB.parent / "checkpoints"
_STEPS = {"overall": "总体", "groups": "分组", "decomposition": "贡献分解", "report": "报告核验"}
_STATUS = {"ready": "可执行", "blocked": "等待", "completed": "完成"}


def display(event: Event) -> None:
    data = event.data
    prefix = f"[+{event.elapsed_ms}ms]"
    if event.kind == "run.started":
        print(prefix, "运行开始", event.run_id)
    elif event.kind == "checkpoint.resumed":
        print(prefix, "从检查点继续", event.run_id)
    elif event.kind == "checkpoint.replayed":
        print(prefix, "任务已经结束，读取原有结果", event.run_id)
    elif event.kind in {"plan.created", "plan.revised"}:
        steps = "、".join(f"{_STEPS[s['id']]}（{_STATUS[s['status']]}）" for s in data["steps"])
        reason = "，发现趋势反转" if data.get("code") == "reversal" else ""
        print(prefix, f"计划第 {data['revision']} 版{reason}", steps)
    elif event.kind == "evidence.reused":
        print(prefix, "使用已有计算结果重新核验")
    elif event.kind == "evidence.invalidated":
        print(prefix, "数据已更换，重新计算相关指标")
    elif event.kind == "session.loaded":
        if data["revision"]:
            print(prefix, f"继续会话 {data['session']}，已载入最近 {data['history_pairs']} 组问答")
        else:
            print(prefix, "新会话", data["session"])
    elif event.kind == "turn.started":
        action = {"planner": "确认任务范围", "verifier": "模型审查报告"}.get(data["stage"], "等待模型决策")
        print(prefix, f"第 {event.turn} 轮，{action}")
    elif event.kind == "model.usage":
        print(prefix, f"本轮 Token 输入 {data['prompt_tokens']}，输出 {data['completion_tokens']}")
    elif event.kind in {"model.succeeded", "model.failed", "model.cancelled"}:
        print(prefix, f"本轮模型请求耗时 {data['duration_ms']}ms")
    elif event.kind == "verification.failed":
        print(prefix, "核验未通过", data["code"])
    elif event.kind == "verification.passed":
        print(prefix, "分析证据已核对")
    elif event.kind == "tool.failed" and data["code"] == "needs_input":
        print(prefix, data["name"], "需要补充信息")
    elif event.kind.startswith("tool."):
        cost = f"{data['duration_ms']}ms" if "duration_ms" in data else ""
        print(prefix, event.kind, data["name"], cost, data.get("summary", ""))
    elif event.kind.startswith("run."):
        print(prefix, event.kind, data.get("reason", ""))
        usage = data["usage"]
        if usage["reported_turns"]:
            print(f"已知 Token 合计 {usage['total_tokens']}（输入 {usage['prompt_tokens']}，"
                  f"输出 {usage['completion_tokens']}）")
        if usage["missing_turns"]:
            print(f"另有 {usage['missing_turns']} 轮用量未知")
        if "answer" in data:
            print(data["answer"])
    sys.stdout.flush()


def json_line(event: Event) -> None:
    print(json.dumps(asdict(event), ensure_ascii=False), flush=True)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", nargs="?", default="", help="分析问题，恢复时可补充说明")
    parser.add_argument("--checkpoint", action="store_true", help="在本机明文保存可恢复的运行状态")
    parser.add_argument("--resume", help="使用原运行 ID 恢复已保存的任务")
    parser.add_argument("--csv", type=Path, required=True, help="已授权的本地汇总表")
    parser.add_argument("--session", help="在本地保存或继续同名会话，要求 CSV 内容一致")
    parser.add_argument("--jsonl", action="store_true", help="输出逐行 JSON 事件")
    parser.add_argument("--trace", type=Path, help="新建仅含运行指标的 JSONL 文件")
    parser.add_argument("--verification", choices=("hybrid", "rules"), default="hybrid",
                        help="默认先核对工具数据，再独立调用模型审查报告。rules 仅做规则核验")
    parser.add_argument("--max-turns", type=int, default=Budget.max_turns)
    parser.add_argument("--max-calls", type=int, default=Budget.max_calls)
    parser.add_argument("--max-tokens", type=int, default=Budget.max_tokens, help="每轮模型输出上限")
    parser.add_argument("--tool-timeout", type=float, default=Budget.tool_timeout, help="单工具超时秒数")
    parser.add_argument("--timeout", type=float, default=Budget.timeout, help="总超时秒数")
    args = parser.parse_args()
    try:
        budget = Budget(max_turns=args.max_turns, max_calls=args.max_calls,
                        timeout=args.timeout, max_tokens=args.max_tokens, tool_timeout=args.tool_timeout)
        table = load_table(args.csv)
        session = Session(args.session, table.version, SESSION_DB) if args.session is not None else None
        with args.trace.open("x", encoding="utf-8") if args.trace else nullcontext() as trace:
            def publish(event: Event) -> None:
                if trace is not None:
                    write_trace(event, trace)
                (json_line if args.jsonl else display)(event)

            async with ModelClient() as model:
                registry = data_registry(table, semantic_review=args.verification == "hybrid")
                directory = CHECKPOINT_DIR if args.checkpoint or args.resume else None
                agent = Agent(model, registry, SYSTEM_PROMPT, budget, session=session, checkpoint_dir=directory)
                result = await agent.run(args.question, on_event=publish, resume_id=args.resume)
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))
    return {"completed": 0, "needs_input": 2, "stopped": 3, "failed": 1}[result.status]


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(130)
