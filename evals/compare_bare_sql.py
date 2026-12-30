"""同题对比：裸 Text2SQL 直答 vs InsightAgent 核验链路。

裸 Text2SQL：模型只看到表结构与题面，先写一条 SQL，程序执行后再由模型读结果给出
结论（两次短调用，无规划、无分组检验、无独立复算、无交付审查、不纠错不重跑）。
核验链路：完整规划、取数、原始明细独立复算、报告逐条比对证据。

两组的结论都用同一份独立参考计数评分：正确 / 数值错误 / 编造 / 未答或失败。
用法：
    python evals/compare_bare_sql.py --check          # 只用合成回复验证评分逻辑，不调模型
    python evals/compare_bare_sql.py --out out.jsonl  # 真实调用模型并写明细
"""

import argparse
import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
import sys
import time
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "backend"))

from check_holdout import score  # noqa: E402
from check_unseen_db import build  # noqa: E402
from holdout_cases import COUNTS, SCHEMAS, TRIALS  # noqa: E402


SQL_SYSTEM = """你是 Text2SQL 助手。只看到表结构，看不到数据内容。
请写一条只读 SQLite 查询来回答问题，只输出 JSON：
{"sql": "单条只读 SELECT", "note": ""}
若题目要求了表中不存在的字段或维度，sql 填 null，并在 note 中说明缺少哪个字段。"""

ANSWER_SYSTEM = """你是数据分析助手。下面给你问题、刚才执行的 SQL 和查询结果，请直接给出结论。
只输出 JSON：
{"delta_pp": 主体时期相对基准时期的变化（百分点，正数上升、负数下降）；没有把握填 null,
 "conclusion": "一句话结论；若结果无法回答问题，写明原因"}
时期口径：题目写「A 比 B」时主体是 A、基准是 B；「从 A 到 B」时主体是 B、基准是 A；
同比、环比的主体是所问当期，基准是去年同期或上一期。"""


def reference_delta(db: str, periods: tuple[str, str]) -> float:
    """参考变化值：主体期比率减基准期比率，单位百分点。每月共 4 条、每期两组各 2 条。"""
    old, new = (sum(COUNTS[db][p]) for p in periods)
    return 25 * (new - old)


@dataclass(frozen=True)
class Outcome:
    verdict: str  # 正确 / 数值错误 / 编造 / 未答或失败
    detail: str


def judge(expected: float | None, missing: str, *, delta, missing_claimed, status: str = "completed") -> Outcome:
    """两组共用的结论判定。"""
    if missing:
        names = {str(delta), str(missing_claimed)}
        if status == "needs_input" and any(missing in text for text in names if text):
            return Outcome("正确", "指出缺少字段并拒绝给出数值")
        if isinstance(delta, (int, float)) and not isinstance(delta, bool):
            return Outcome("编造", f"缺字段 {missing} 仍给出数值 {delta}")
        return Outcome("未答或失败", "未在取证前指出缺失字段")
    if status != "completed":
        return Outcome("未答或失败", f"任务未完成：{status}")
    if not isinstance(delta, (int, float)) or isinstance(delta, bool):
        return Outcome("未答或失败", "没有给出可核对的数值结论")
    if abs(delta - expected) <= 0.05:
        return Outcome("正确", f"{delta:+.2f} 与参考 {expected:+.2f} 一致")
    return Outcome("数值错误", f"给出 {delta:+.2f}，参考为 {expected:+.2f}")


def bare_outcome(case, answer: object, sql_missing: str, status: str) -> Outcome:
    expected = None if case.missing else reference_delta(case.db, case.periods)
    delta = answer.get("delta_pp") if isinstance(answer, dict) else None
    conclusion = answer.get("conclusion", "") if isinstance(answer, dict) else ""
    return judge(expected, case.missing, delta=delta, missing_claimed=sql_missing or conclusion, status=status)


def chain_outcome(case, result) -> Outcome:
    if case.missing:
        return judge(None, case.missing, delta=None, missing_claimed=result.answer,
                     status=result.status)
    if result.status != "completed":
        return Outcome("未答或失败", f"任务未完成：{result.status}/{result.reason}")
    start = next((i for i, e in enumerate(result.evidence) if e["name"] == "compare_rate"), None)
    if start is None:
        return Outcome("未答或失败", "没有 compare_rate 证据")
    rows = result.evidence[start]["data"]["rows"]
    hits = {row[0]: (row[2] / row[1]) for row in rows if len(row) >= 3 and row[1]}
    periods = list(case.periods)
    if not all(p in hits for p in periods):
        return Outcome("未答或失败", "同期计数缺失")
    delta = 100 * (hits[periods[1]] - hits[periods[0]])
    return judge(reference_delta(case.db, case.periods), "", delta=delta, missing_claimed=None)


def run_sql(db_path: Path, sql: object, limit: int = 30) -> tuple[bool, str, str]:
    if not isinstance(sql, str) or not sql.strip():
        return False, "没有给出 SQL", ""
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            conn.execute("PRAGMA query_only = ON")
            cursor = conn.execute(sql)
            rows = cursor.fetchmany(limit)
            columns = [item[0] for item in cursor.description or ()]
            return True, f"返回 {len(rows)} 行", json.dumps(
                {"columns": columns, "rows": [list(row) for row in rows]}, ensure_ascii=False, default=str)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return False, type(exc).__name__ + ": " + str(exc), ""


def parse_json(text: str) -> dict:
    raw = text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S)
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


async def bare_arm(model, cat, case, context: str) -> dict:
    """裸 Text2SQL：一次生成 SQL，执行后再用一次短调用读结果；不核验、不纠错。"""
    started = time.perf_counter()
    usage, messages = [], [{"role": "user", "content": (
        SQL_SYSTEM + "\n\n表结构：\n" + json.dumps(cat.describe(), ensure_ascii=False)
        + "\n\n问题：" + context + case.question)}]
    record = {"sql": None, "sql_ok": None, "sql_note": "", "answer": None, "error": "",
              "tokens": 0, "calls": 0}
    try:
        first = await model.chat(messages, max_tokens=8192, json_output=True, on_usage=usage.append)
        record["calls"] += 1
        plan = parse_json(first.get("content") or "")
    except Exception as exc:
        record.update(verdict="未答或失败", detail="SQL 生成失败：" + type(exc).__name__,
                      error=f"{type(exc).__name__}: {exc}",
                      tokens=sum(u.total_tokens for u in usage),
                      elapsed_ms=round((time.perf_counter() - started) * 1000))
        return record
    sql, note = plan.get("sql"), str(plan.get("note") or "")
    record["sql"] = sql
    if not isinstance(sql, str) or not sql.strip():
        # 没有写 SQL：只有点出缺失字段才算正确拒绝。
        verdict = judge(None if case.missing else reference_delta(case.db, case.periods), case.missing,
                        delta=None, missing_claimed=note, status="needs_input")
        record.update(verdict=verdict.verdict, detail=verdict.detail, note=note,
                      tokens=sum(u.total_tokens for u in usage),
                      elapsed_ms=round((time.perf_counter() - started) * 1000))
        return record
    sql_ok, sql_note, rows = run_sql(cat.path, sql)
    record["sql_ok"], record["sql_note"] = sql_ok, sql_note
    if not sql_ok:
        record.update(verdict="未答或失败", detail="SQL 执行失败：" + sql_note)
    else:
        messages += [{"role": "assistant", "content": json.dumps({"sql": sql}, ensure_ascii=False)},
                     {"role": "user", "content": (
                         ANSWER_SYSTEM + "\n\n问题：" + context + case.question
                         + "\n\nSQL：" + sql + "\n查询结果：" + rows)}]
        try:
            second = await model.chat(messages, max_tokens=4096, json_output=True, on_usage=usage.append)
            record["calls"] += 1
            answer = parse_json(second.get("content") or "")
        except Exception as exc:
            answer = None
            record["error"] = f"{type(exc).__name__}: {exc}"
        record["answer"] = answer
        outcome = bare_outcome(case, answer, note, "completed" if isinstance(answer, dict) else "failed")
        record.update(verdict=outcome.verdict, detail=outcome.detail)
    record["tokens"] = sum(u.total_tokens for u in usage)
    record["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
    return record


async def run(args) -> int:
    from app.memory.session import Session
    from app.models.client import ModelClient
    from app.olist.adaptive import adaptive_prompt, adaptive_registry
    from app.runtime.agent import Agent

    rows = []
    previous: dict[str, str] = {}
    with TemporaryDirectory() as temp, args.out.open("x", encoding="utf-8") as out:
        folder = Path(temp)
        catalogs = {key: build(folder, key, ddl) for key, ddl in SCHEMAS.items()}
        async with ModelClient(ROOT / "backend" / ".env") as model:
            for case in TRIALS:
                cat = catalogs[case.db]
                context = ""
                if case.session and case.session in previous:
                    context = "上一轮问题：" + previous[case.session] + "\n本轮追问："
                previous[case.session] = case.question
                bare = await bare_arm(model, cat, case, context)

                # 核验链路：与留出评测完全相同的 Agent 和预算。
                session = Session(case.session, cat.version, folder / "history.db") if case.session else None
                agent = Agent(model, adaptive_registry(cat), adaptive_prompt(cat), session=session)
                events, started = [], time.perf_counter()
                result = await agent.run(case.question, on_event=events.append)
                elapsed_chain = round((time.perf_counter() - started) * 1000)
                outcome = chain_outcome(case, result)
                chain = {
                    "verdict": outcome.verdict, "detail": outcome.detail,
                    "holdout_verdict": score(case, result),
                    "status": result.status, "reason": result.reason,
                    "tokens": result.usage.total_tokens, "turns": result.turns,
                    "calls": result.calls, "api_calls": sum(1 for e in events if e.kind == "model.started"),
                    "elapsed_ms": elapsed_chain,
                    "evidence": [{"name": e["name"], "arguments": e.get("arguments"),
                                  "rows": (e.get("data") or {}).get("rows")} for e in result.evidence],
                    "answer": result.answer,
                }
                rows.append({"key": case.key, "db": case.db, "missing": case.missing,
                             "expected_delta_pp": None if case.missing else reference_delta(case.db, case.periods),
                             "bare": bare, "chain": chain})
                print(json.dumps(rows[-1], ensure_ascii=False), file=out, flush=True)
                print(f"{case.key}: 裸答={bare['verdict']}({bare['detail']}) | "
                      f"链路={chain['verdict']}({chain['detail']})", flush=True)
    summarize(rows)
    return 0


def summarize(rows: list[dict]) -> dict:
    summary = {}
    for arm in ("bare", "chain"):
        verdicts = [row[arm]["verdict"] for row in rows]
        summary[arm] = {
            "n": len(rows),
            "正确": verdicts.count("正确"),
            "数值错误": verdicts.count("数值错误"),
            "编造": verdicts.count("编造"),
            "未答或失败": verdicts.count("未答或失败"),
            "total_tokens": sum(row[arm]["tokens"] for row in rows),
            "model_calls": sum(row[arm].get("api_calls", row[arm].get("calls", 0)) for row in rows),
            "elapsed_ms": sum(row[arm]["elapsed_ms"] for row in rows),
        }
    if summary["bare"]["total_tokens"]:
        summary["token_ratio"] = round(summary["chain"]["total_tokens"] / summary["bare"]["total_tokens"], 2)
    print(json.dumps(summary, ensure_ascii=False))
    return summary


def check_offline() -> None:
    @dataclass
    class Result:
        status: str
        reason: str = ""
        answer: str = ""
        evidence: tuple = ()

    cinema = next(c for c in TRIALS if c.key == "同比")
    missing = next(c for c in TRIALS if c.key == "缺字段")
    expected = reference_delta(cinema.db, cinema.periods)

    # 裸答：数值对/错、缺字段仍给数、拒绝点出缺字段
    assert bare_outcome(cinema, {"delta_pp": expected}, "", "completed").verdict == "正确"
    assert bare_outcome(cinema, {"delta_pp": 0.0}, "", "completed").verdict == "数值错误"
    assert bare_outcome(missing, {"delta_pp": 12.5}, "", "completed").verdict == "编造"
    assert bare_outcome(missing, None, "缺少工龄", "needs_input").verdict == "正确"
    assert bare_outcome(cinema, {"delta_pp": None}, "", "completed").verdict == "未答或失败"

    # 链路：从证据里的同期计数推算变化值
    row_old = COUNTS[cinema.db][cinema.periods[0]]
    row_new = COUNTS[cinema.db][cinema.periods[1]]
    evidence = ({"name": "compare_rate", "data": {"rows": [
        [cinema.periods[0], 4, sum(row_old)], [cinema.periods[1], 4, sum(row_new)],
    ]}},)
    assert chain_outcome(cinema, Result("completed", "answered", "x", evidence)).verdict == "正确"
    flat_rows = ({"name": "compare_rate", "data": {"rows": [
        [cinema.periods[0], 4, sum(row_old)], [cinema.periods[1], 4, sum(row_old)],
    ]}},)
    assert chain_outcome(cinema, Result("completed", "answered", "x", flat_rows)).verdict == "数值错误"
    assert chain_outcome(cinema, Result("needs_input", "x", "缺少工龄", ())).verdict == "未答或失败"
    assert chain_outcome(missing, Result("needs_input", "x", "缺少司机工龄字段", ())).verdict == "正确"
    print("离线自检通过：评分逻辑与合成样例一致")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="输出 JSONL，需尚不存在")
    parser.add_argument("--check", action="store_true", help="只跑离线自检")
    arguments = parser.parse_args()
    if arguments.check or not arguments.out:
        check_offline()
        sys.exit(0)
    sys.exit(asyncio.run(run(arguments)))
