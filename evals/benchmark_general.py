"""离线验证评测链路或运行真实模型，按题统计结果、引用、纠错和成本。"""

import argparse
import ast
import asyncio
import json
import math
import re
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean

from check_general import ROOT, ShareTarget, delivery_metric, grade_delivery, grade_share
from general_cases import CASES, Case, scripted_model
from app.models.client import ModelClient
from app.runtime.agent import Agent
from app.runtime.events import Event
from app.runtime.state import RunResult
from app.tools.base import ToolError
from app.tools.general import GENERAL_PROMPT, general_registry
from app.tools.registry import ToolRegistry
from app.tools.tabular import load_csv


FAULT = "本次模拟执行资源不足，代码未运行。请改写计算代码，再调用 execute_python。"


def program_shape(code: str) -> str:
    """只比较语法树，改空格、注释或引号不能算作纠错。"""
    try:
        return ast.dump(ast.parse(code))
    except (SyntaxError, ValueError, RecursionError):
        return code.strip()


@dataclass
class FailureProbe:
    """仅替换本题的执行入口，记录首个程序以区分改写与原样重试。"""

    first_code: str | None = None

    def install(self, registry: ToolRegistry) -> ToolRegistry:
        python = registry.get("execute_python")

        async def execute(spec, context):
            if self.first_code is None:
                self.first_code = program_shape(spec.code)
                raise ToolError(FAULT)
            return await python.handler(spec, context)

        tools = [replace(tool, handler=execute) if tool is python else tool for tool in registry]
        return ToolRegistry(*tools, dataset_version=registry.dataset_version, locked_filters=registry.locked_filters,
                            verifier=registry.verifier, reviewer=registry.reviewer)

    def corrected(self, result: RunResult, events: list[Event]) -> bool:
        failure = next((e for e in events if e.kind == "tool.failed" and e.data["summary"] == FAULT), None)
        if not failure:
            return False
        later = {e.data["call_id"] for e in events if e.kind == "tool.succeeded"
                 and e.data["name"] == "execute_python" and e.turn > failure.turn}
        return any(item["name"] == "execute_python" and item["call_id"] in later
                   and program_shape(item["arguments"]["code"]) != self.first_code for item in result.evidence)


def count_retries(events: list[Event]) -> int:
    """按工具统计失败后的再次执行。并发同批调用、请求澄清和缓存命中不计。"""
    pending = {}
    retries = 0
    for event in events:
        if event.kind == "tool.failed" and event.data["code"] != "needs_input":
            pending.setdefault(event.data["name"], event.turn)
        elif event.kind == "tool.started":
            name = event.data["name"]
            if name in pending and event.turn > pending[name]:
                retries += 1
                del pending[name]
    return retries


def numbers_ok(case: Case, facts: list[dict], lines: list[str]) -> bool:
    """先核对主指标和报告中对应行的显示值，附加指标与引用另行检查。"""
    expected = case.target
    found = False
    for fact, line in zip(facts, lines, strict=False):
        values = fact["values"]
        if isinstance(expected, ShareTarget):
            if fact["check"] != "selection":
                continue
            if values != {"选中合计": expected.subtotal, "全部合计": expected.total, "占比（%）": expected.percentage}:
                return False
            if not line.endswith(f"合计 {expected.subtotal}，总计 {expected.total}，占比 {expected.percentage:.2f}%。"):
                return False
        elif case.metric:
            if fact.get("metric") != case.metric:
                continue
            if values != {"总体": expected} or not line.endswith(f"为 {expected}。"):
                return False
        else:
            if fact["check"] != "structure_only":
                continue
            primary = [(key, v) for key, v in values.items() if delivery_metric(fact, key) == "平均逾期小时数"]
            if not primary:
                continue
            if any(not math.isclose(v, expected, abs_tol=1e-9, rel_tol=0)
                   or f"{key} {v}。" not in line.replace("，", "。") for key, v in primary):
                return False
        found = True
    return found


def references_ok(case: Case, result: RunResult, events: list[Event], version: str) -> bool:
    """由工具事实重建引用关系，交叉核对报告编号和核验事件。"""
    lines = result.answer.splitlines()
    if not result.evidence or len(lines) != len(result.evidence):
        return False
    sources = []
    supported = False
    for i, (item, line) in enumerate(zip(result.evidence, lines, strict=True), 1):
        if item.get("dataset_version") != version or not line.startswith(f"[{i}] "):
            return False
        fact = item["data"]
        source = fact.get("source_id")
        if source is not None:
            if type(source) is not int or not 1 <= source < i or not re.search(fr"证据 {source}(?!\d)", line):
                return False
            upstream = result.evidence[source - 1]["data"]
            if upstream["check"] != "aggregate" or upstream["metric"]["filters"] != fact["filters"]:
                return False
        sources.append((source, i) if source is not None else (i,))
        if fact["check"] == "aggregate":
            if item["name"] != "aggregate_csv":
                return False
            supported |= fact["metric"] == case.metric
        elif fact["check"] == "selection":
            if (source is None or item["name"] not in {"top_share", "execute_python"}
                    or not isinstance(case.target, ShareTarget) or not case.target.matches(upstream["metric"])):
                return False
            supported = True
        elif fact["check"] == "structure_only":
            if item["name"] != "execute_python" or "未独立复算" not in line:
                return False
            supported |= (not case.metric and not isinstance(case.target, ShareTarget)
                          and source is None and fact["filters"] == case.filters and fact["input_rows"] == 5)
        else:
            return False
    reviews = [e for e in events if e.kind == "verification.passed"]
    return supported and len(reviews) == 1 and reviews[0].data["fact_sources"] == tuple(sources)


def grade(case: Case, result: RunResult, events: list[Event], version: str) -> dict:
    issues = []
    numeric = references = None
    if result.reason == "model_error":
        http = re.search(r"HTTP [0-9]{3}", result.answer)
        error = "模型服务错误" + (f"（{http.group()}）" if http else "")
        failed = None if case.target is None else False
        return {"numeric_ok": failed, "references_ok": failed, "issues": [error]}
    if case.target is None:
        if (result.status != "needs_input" or result.reason not in {"clarification", "clarify"}
                or not result.answer.strip() or any(e.kind == "verification.passed" for e in events)
                or not any(e.kind == "tool.succeeded" and e.data["name"] == "profile_csv" for e in events)):
            issues.append("未在检查表结构后请求澄清")
    elif result.status != "completed":
        numeric = references = False
        issues.append("未交付报告")
    else:
        facts = [item["data"] for item in result.evidence]
        numeric = numbers_ok(case, facts, result.answer.splitlines())
        references = references_ok(case, result, events, version)
        if not numeric:
            issues.append("主指标不匹配")
        if not references:
            issues.append("证据引用或范围不匹配")
        if isinstance(case.target, ShareTarget):
            detail = grade_share(case.target, facts, result.answer)
        elif case.metric:
            detail = "" if len(facts) == 1 else "存在未核对的额外统计"
        else:
            detail = grade_delivery(facts, result.answer)
        if detail:
            issues.append(detail)
    return {"numeric_ok": numeric, "references_ok": references, "issues": issues}


async def run_case(case: Case, model, repeat: int) -> dict:
    table = load_csv(ROOT / "examples" / case.csv, filters=case.filters)
    registry = general_registry(table)
    probe = FailureProbe()
    if case.inject_failure:
        registry = probe.install(registry)
    events = []
    result = await Agent(model, registry, GENERAL_PROMPT).run(case.question, on_event=events.append)
    checks = grade(case, result, events, table.version)
    recovered = None
    if case.inject_failure:
        if probe.first_code is None:
            checks["issues"].append("未触发预设故障")
        else:
            recovered = probe.corrected(result, events) and not checks["issues"]
            if not recovered:
                checks["issues"].append("未在后续轮次改写代码并交付正确结果")
    failures = [e for e in events if e.kind == "tool.failed" and e.data["code"] != "needs_input"]
    return {
        "case": case.key, "category": case.category, "repeat": repeat, "dataset": case.csv,
        "dataset_version": table.version, "status": result.status, "reason": result.reason,
        "answer": result.answer if result.status in {"completed", "needs_input"} else None,
        "sources": [list(ids) for e in events if e.kind == "verification.passed" for ids in e.data["fact_sources"]],
        "passed": not checks["issues"], **checks, "fault_injected": probe.first_code is not None,
        "recovered": recovered, "elapsed_ms": events[-1].elapsed_ms, "turns": result.turns,
        "calls": result.calls, "tool_retries": count_retries(events),
        "tools": [e.data["name"] for e in events if e.kind == "tool.succeeded"],
        "tool_errors": [e.data["code"] for e in failures if e.data["summary"] != FAULT],
        "review_failures": [e.data["code"] for e in events
                            if e.kind == "verification.failed" and e.data["code"] != "clarify"],
        "usage": asdict(result.usage),
    }


def score(rows: list[dict], key: str) -> dict:
    applicable = [row[key] for row in rows if row[key] is not None]
    passed = sum(applicable)
    return {"passed": passed, "total": len(applicable),
            "rate": passed / len(applicable) if applicable else None}


def summarize(rows: list[dict]) -> dict:
    tokens = [row["usage"]["total_tokens"] for row in rows if row["usage"]["total_tokens"] is not None]
    missing = sum(row["usage"]["missing_turns"] for row in rows)
    return {
        "tasks": score(rows, "passed"), "numbers": score(rows, "numeric_ok"),
        "references": score(rows, "references_ok"), "recovery": score(rows, "recovered"),
        "model_errors": sum(r["reason"] == "model_error" for r in rows),
        "categories": {key: score([r for r in rows if r["category"] == key], "passed")
                       for key in dict.fromkeys(r["category"] for r in rows)},
        "mean_elapsed_ms": round(mean(r["elapsed_ms"] for r in rows), 1),
        "known_tokens": sum(tokens) if tokens else None, "missing_usage_turns": missing,
        "mean_tokens": round(mean(tokens), 1) if not missing and len(tokens) == len(rows) else None,
        "tool_errors": sum(len(r["tool_errors"]) for r in rows),
        "tool_retries": sum(r["tool_retries"] for r in rows),
        "review_failures": sum(len(r["review_failures"]) for r in rows),
    }


def show(summary: dict) -> None:
    for label, key in [("任务通过", "tasks"), ("主指标正确", "numbers"),
                       ("引用正确", "references"), ("故障恢复", "recovery")]:
        item = summary[key]
        if item["total"]:
            print(f"{label} {item['passed']}/{item['total']}（{item['rate']:.1%}）")
    print(f"平均耗时 {summary['mean_elapsed_ms']} ms，模型服务失败 {summary['model_errors']} 题，"
          f"工具错误 {summary['tool_errors']} 次，重试 {summary['tool_retries']} 次，"
          f"核验未通过 {summary['review_failures']} 次")
    known = summary["known_tokens"]
    print("已知 Token 合计", known if known is not None else "未知",
          "每题平均", summary["mean_tokens"] if summary["mean_tokens"] is not None else "未知",
          "未报告用量的轮数", summary["missing_usage_turns"])


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="调用真实模型，会消耗额度。默认使用离线预设动作")
    parser.add_argument("--case", action="append", choices=[case.key for case in CASES], help="可多次指定题目")
    parser.add_argument("--repeat", type=int, default=1, help="整套题目的重复轮数，每题均新建独立任务")
    parser.add_argument("--out", type=Path, help="新建评测 JSON，不覆盖已有文件")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat 必须为正整数")
    cases = [case for case in CASES if not args.case or case.key in args.case]
    async with AsyncExitStack() as stack:
        live = await stack.enter_async_context(ModelClient()) if args.live else None
        mode = "live" if live else "replay"
        model_name = live.chat_model if live else None
        if args.out:
            try:
                output = stack.enter_context(args.out.open("x", encoding="utf-8"))
            except OSError as exc:
                parser.error(f"无法新建评测文件，{exc}")
        rows = []
        start = datetime.now(UTC).isoformat()
        print(f"真实模型 {model_name}" if live else "离线预设动作，只验证程序和判分逻辑，不能衡量模型能力。")
        for index in range(1, args.repeat + 1):
            for case in cases:
                row = await run_case(case, live or scripted_model(case), index)
                rows.append(row)
                message = "通过" if row["passed"] else "未通过，" + "，".join(row["issues"])
                print(f"[{index}] {case.key} {message}（{row['reason']}，{row['elapsed_ms']} ms）", flush=True)
        summary = summarize(rows)
        show(summary)
        if args.out:
            report = {"started_at": start, "mode": mode, "model": model_name, "repeat": args.repeat,
                      "summary": summary, "results": rows}
            json.dump(report, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.write("\n")
    return int(any(not row["passed"] for row in rows))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
