"""只比较成对的完整试验记录。失败、停止、澄清都计入总开销。"""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from statistics import mean
from types import SimpleNamespace

from adaptive_cases import CASES, ddl
from adaptive_grading import grade


def read(path, arm):
    records = {}
    questions = {case.key: case for case in CASES}
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        case = questions[record["case"]]
        key = (record["trial"], case.key)
        if key in records or record["arm"] != arm or record["trial"] < 1:
            raise ValueError(f"记录重复、编号或组别不符 {key}")
        if (record["question"] != case.question or record["clarification"] != bool(case.missing)
                or record["dataset"] != hashlib.sha256(ddl(case.db).encode()).hexdigest()):
            raise ValueError(f"题面或数据版本不符 {key}")
        # 旧记录也用当前的独立评分器复核，不采信文件中缓存的通过标记。
        error = grade(case, SimpleNamespace(**record))
        records[key] = dict(record, error=error, passed=not error,
                            wrong_release=bool(error and record["status"] == "completed"))
    return records


def summarize(records):
    items = list(records.values())
    first = [r for r in items if r["trial"] == 1]
    questions = [r for r in items if not r["clarification"]]
    clarifications = [r for r in items if r["clarification"]]
    passed = Counter(r["case"] for r in items if r["passed"])
    return {
        "first_passed": sum(r["passed"] for r in first),
        "always_passed": sum(all(r["passed"] for r in items if r["case"] == c.key) for c in CASES),
        "cases": {case.key: passed[case.key] for case in CASES},
        "answered_correctly": sum(r["passed"] for r in questions),
        "correct_clarifications": sum(r["passed"] for r in clarifications),
        "wrong_releases": sum(r["wrong_release"] for r in items),
        "passed": sum(passed.values()),
        "mean_successful_queries": mean(sum("sql" in e["data"] for e in r["evidence"]) for r in items),
        "mean_calls": mean(r["calls"] for r in items),
        "mean_seconds": round(mean(r["seconds"] for r in items), 2),
        "mean_tokens": (mean(r["tokens"] for r in items) if all(r["tokens"] is not None for r in items) else None),
        "failures": [{"trial": r["trial"], "case": r["case"], "error": r["error"],
                      "rejected": r["rejected"]} for r in items if not r["passed"]],
    }


def compare(before, after):
    a, b = read(before, "baseline"), read(after, "adaptive")
    trials = max((n for n, _ in a), default=0)
    if trials < 2 or set(a) != set(b) or set(a) != {(n, c.key) for n in range(1, trials+1) for c in CASES}:
        raise ValueError("两组记录必须覆盖全部题目，至少两轮且逐题配对。")
    config = {json.dumps([r["model"], r["budget"]], sort_keys=True) for r in (*a.values(), *b.values())}
    if len(config) != 1:
        raise ValueError("模型或预算不一致，不能比较。")
    model, budget = json.loads(config.pop())
    return {"model": model, "budget": budget, "trials": trials, "cases": len(CASES),
            "baseline": summarize(a), "adaptive": summarize(b)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("adaptive", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.baseline, args.adaptive), ensure_ascii=False, indent=2))
