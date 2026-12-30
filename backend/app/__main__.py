"""命令行运行转化率分析、通用单表分析或 Olist 多表分析。"""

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
from app.runtime.state import RunResult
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
        steps = "、".join(f"{s.get('label') or _STEPS[s['id']]}（{_STATUS[s['status']]}）" for s in data["steps"])
        reason = "，发现趋势反转" if data.get("code") == "reversal" else ""
        print(prefix, f"计划第 {data['revision']} 版{reason}", steps)
    elif event.kind == "evidence.reused":
        print(prefix, "使用已有计算结果重新核验")
    elif event.kind == "evidence.invalidated":
        print(prefix, "数据或问题范围已更改，重新计算相关指标")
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
        print(prefix, "报告含未独立复算的探索结果" if data["code"] == "exploratory" else "分析证据已核对")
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


def export_evidence(path: Path, result: RunResult, version: str) -> None:
    # 多表证据含实际 SQL。原始消息、Python 脚本和其他调用参数留在运行时。
    facts = [{"id": i, "tool": item["name"], "data": item["data"]}
             for i, item in enumerate(result.evidence, 1)]
    record = {"run_id": result.run_id, "dataset_version": version, "facts": facts}
    with path.open("x", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", nargs="?", default="", help="分析问题，恢复时可补充说明")
    parser.add_argument("--checkpoint", action="store_true", help="在本机明文保存可恢复的运行状态")
    parser.add_argument("--resume", help="使用原运行 ID 恢复已保存的任务")
    parser.add_argument("--csv", type=Path, help="单表模式必填，已授权的本地 CSV")
    parser.add_argument("--mode", choices=("conversion", "general", "olist"), default="conversion",
                        help="默认分析转化率。general 分析单表，olist 只读查询本地 Olist 数据库")
    parser.add_argument("--filter", action="append", default=[], metavar="列=值",
                        help="仅 general，执行前锁定等值筛选范围，可重复指定不同列")
    parser.add_argument("--sandbox", choices=("monty", "docker"), default="monty",
                        help="通用模式使用的执行环境，Docker 需预先构建分析镜像")
    parser.add_argument("--session", help="在本地保存或继续同名会话，要求数据版本一致")
    parser.add_argument("--jsonl", action="store_true", help="输出逐行 JSON 事件")
    parser.add_argument("--adaptive", action="store_true", help="实验性两期比率调查，模型按证据选择分组和复查，仅限 olist")
    parser.add_argument("--hybrid-search", action="store_true",
                        help="仅限 olist，向硅基流动发送问题和业务口径进行向量检索与重排")
    parser.add_argument("--trace", type=Path, help="新建仅含运行指标的 JSONL 文件")
    parser.add_argument("--evidence-out", type=Path, help="通用或多表分析成功后保存证据，多表包含 SQL")
    parser.add_argument("--verification", choices=("hybrid", "rules"), default="hybrid",
                        help="默认独立调用模型审查报告，自主调查还会预检字段。rules 仅做规则核验")
    parser.add_argument("--prune", type=float, metavar="DAYS", default=None,
                        help="按 TTL（天）清理本地检查点与非运行中的历史运行，不执行分析")
    parser.add_argument("--max-turns", type=int, default=Budget.max_turns)
    parser.add_argument("--max-calls", type=int, default=Budget.max_calls)
    parser.add_argument("--max-tokens", type=int, default=Budget.max_tokens, help="每轮模型输出上限")
    parser.add_argument("--max-context-chars", type=int, default=Budget.max_context_chars,
                        help="单次运行内工具消息总字符上限，超出时最早的结果被折叠")
    parser.add_argument("--tool-timeout", type=float, default=Budget.tool_timeout, help="单工具超时秒数")
    parser.add_argument("--timeout", type=float, default=Budget.timeout, help="总超时秒数")
    args = parser.parse_args()
    if args.prune is not None:
        from app.maintenance import prune

        # 命令行检查点在 .insightagent/checkpoints，工作台数据在 .insightagent/web；两处都要清。
        totals = {"checkpoints": 0, "runs": 0, "conversations": 0}
        for target in (CHECKPOINT_DIR.parent, CHECKPOINT_DIR.parent / "web"):
            if not target.is_dir():
                continue
            for key, value in prune(target, days=args.prune).items():
                totals[key] = totals.get(key, 0) + value
        print(f"已清理检查点 {totals['checkpoints']} 个、历史运行 {totals['runs']} 条、"
              f"会话关联 {totals['conversations']} 条")
        return 0
    if args.adaptive and (args.mode != "olist" or args.hybrid_search):
        parser.error("--adaptive 仅适用于 olist 的独立比率调查，不能同时使用 --hybrid-search")
    if args.hybrid_search and args.mode != "olist":
        parser.error("--hybrid-search 仅适用于 --mode olist")
    if args.mode == "olist" and args.csv:
        parser.error("olist 使用预先导入的数据库，不接受 --csv")
    if args.mode != "olist" and not args.csv:
        parser.error("单表分析需要 --csv")
    if (args.filter or args.sandbox == "docker") and args.mode != "general":
        parser.error("--filter 和 Docker 沙箱仅适用于 --mode general")
    if args.evidence_out and args.mode == "conversion":
        parser.error("--evidence-out 仅适用于 general 或 olist")
    if args.evidence_out and (args.evidence_out.exists() or
                              (args.trace and args.trace.resolve() == args.evidence_out.resolve())):
        parser.error("证据文件必须是新路径，不能覆盖已有文件或追踪文件")
    filters = {}
    for condition in args.filter:
        column, sep, value = condition.partition("=")
        column = column.strip()
        if not sep or not column or column in filters:
            parser.error("--filter 需要不重复的 列=值")
        filters[column] = value.strip()
    try:
        budget = Budget(max_turns=args.max_turns, max_calls=args.max_calls,
                        timeout=args.timeout, max_tokens=args.max_tokens, tool_timeout=args.tool_timeout,
                        max_context_chars=args.max_context_chars)
        hybrid = args.verification == "hybrid"
        if args.mode == "olist":
            from app.olist.agent import PROMPT, olist_registry
            from app.olist.catalog import load_catalog

            table = load_catalog()
            prompt = PROMPT
            if args.adaptive:
                from app.olist.adaptive import adaptive_prompt, adaptive_registry

                prompt = adaptive_prompt(table)
                registry = adaptive_registry(table, semantic_review=hybrid)
        elif args.mode == "general":
            from app.tools.general import GENERAL_PROMPT, general_registry
            from app.tools.tabular import load_csv

            table = load_csv(args.csv, filters=filters)
            registry = general_registry(table, semantic_review=hybrid, docker=args.sandbox == "docker")
            prompt = GENERAL_PROMPT
        else:
            table = load_table(args.csv)
            registry = data_registry(table, semantic_review=hybrid)
            prompt = SYSTEM_PROMPT
        session = Session(args.session, table.version, SESSION_DB) if args.session is not None else None
        with args.trace.open("x", encoding="utf-8") if args.trace else nullcontext() as trace:
            def publish(event: Event) -> None:
                if trace is not None:
                    write_trace(event, trace)
                (json_line if args.jsonl else display)(event)

            async with ModelClient() as model:
                if args.mode == "olist" and not args.adaptive:
                    from app.retrieval.business import OLIST
                    from app.retrieval.hybrid import HybridSearch

                    retriever = HybridSearch(OLIST, model) if args.hybrid_search else None
                    registry = olist_registry(table, semantic_review=hybrid, retriever=retriever)
                directory = CHECKPOINT_DIR if args.checkpoint or args.resume else None
                agent = Agent(model, registry, prompt, budget, session=session, checkpoint_dir=directory)
                result = await agent.run(args.question, on_event=publish, resume_id=args.resume)
                if args.evidence_out and result.status == "completed":
                    export_evidence(args.evidence_out, result, table.version)
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))
    return {"completed": 0, "needs_input": 2, "stopped": 3, "failed": 1}[result.status]


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
