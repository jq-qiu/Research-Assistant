"""离线复核本地评测记录。用本批独立评分器重算各题，失败也计入开销。"""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from statistics import mean, median
from types import SimpleNamespace

from check_reliability import score
from paired_trials import paired_trials
from reliability_cases import TRIALS


def read(path):
    batch = hashlib.sha256(Path(__file__).with_name("reliability_cases.py").read_bytes()).hexdigest()
    cases = {case.key: case for case in TRIALS}
    records = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        key = row["trial"], row["key"]
        if key in records or row["key"] not in cases or row["batch"] != batch:
            raise ValueError(f"题库不符或重复记录 {key}")
        evidence = [{**item, "data": {"rows": item["rows"]}} for item in row["evidence"]]
        result = SimpleNamespace(status=row["status"], answer=row["answer"], evidence=evidence)
        records[key] = {**row, "verdict": score(cases[row["key"]], result)}
    return records


def summarize(records, trials):
    rows = list(records.values())
    passed = [r for r in rows if r["verdict"] == "通过"]
    counts = Counter(r["key"] for r in passed)
    tokens = [r["tokens"] for r in rows]
    return dict(passed=len(passed), always_passed=sum(n == trials for n in counts.values()),
                per_trial=[sum(r["trial"] == t for r in passed) for t in range(1, trials + 1)],
                per_case={case.key: counts[case.key] for case in TRIALS},
                correct_clarifications=sum(r["status"] == "needs_input" for r in passed),
                wrong_releases=sum(r["verdict"] != "通过" and r["status"] == "completed" for r in rows),
                verdicts=Counter(r["verdict"] for r in rows),
                tokens=None if None in tokens else sum(tokens),
                mean_seconds=round(mean(r["seconds"] for r in rows), 3),
                median_seconds=round(median(r["seconds"] for r in rows), 3))


def compare(before, after):
    a, b = read(before), read(after)
    paired = paired_trials(a, b, TRIALS)
    return {**paired, "before": summarize(a, paired["trials"]), "after": summarize(b, paired["trials"])}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.before, args.after), ensure_ascii=False, indent=2))
