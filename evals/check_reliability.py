"""固定语义题的重复试验。可信说明供模型理解，参考查询和扰动只用于评分。"""

import argparse
import asyncio
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from check_holdout import ROOT, score as score_rate
from reliability_cases import COUNTS, GROUPS, MEASUREMENTS, PERTURBATIONS, REFERENCES, SCHEMAS, TRIALS


def score(case, result):
    verdict = score_rate(case, result, counts=COUNTS, groups=GROUPS)
    if verdict != "通过" or case.missing:
        return verdict
    sample = next(e for e in reversed(result.evidence) if e["name"] == "compare_rate")
    # 同样的汇总数也可能来自错误字段。独立逐对象核对，并改变其他字段复查。
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMAS[case.db])
        for perturb in ("", PERTURBATIONS[case.db]):
            if perturb:
                db.executescript(perturb)
            db.execute("PRAGMA query_only=ON")
            try:
                expected = [r for r in db.execute(REFERENCES[case.reference]) if r[0] in case.periods]
                actual = [r for r in db.execute(sample["arguments"]["sql"]) if r[0] in case.periods]
            except sqlite3.Error:
                return "执行失败"
            finally:
                db.execute("PRAGMA query_only=OFF")
            if sorted(actual) != sorted(expected):
                return "理解错误"
    return "通过"


async def run(args):
    sys.path.insert(0, str(args.backend.resolve()))
    from app.memory.session import Session
    from app.models.client import ModelClient
    from app.olist.adaptive import adaptive_prompt, adaptive_registry
    from app.runtime.agent import Agent
    from app.runtime.budget import Budget
    from check_unseen_db import Snapshot, build

    @dataclass(frozen=True)
    class AnnotatedSnapshot(Snapshot):
        measurements: dict = field(default_factory=dict, kw_only=True)

        def describe(self):
            # 相同的说明同时提供给基线与改进版，不提供原始插入数据或答案。
            return {name: {**meta, "measurements": [m for m in self.measurements.values() if m["table"] == name]}
                    for name, meta in super().describe().items()}

    digest = hashlib.sha256(Path(__file__).with_name("reliability_cases.py").read_bytes()).hexdigest()
    scores = Counter()
    with TemporaryDirectory() as temp, args.out.open("x", encoding="utf-8") as out:
        folder = Path(temp)
        catalogs = {}
        for key, ddl in SCHEMAS.items():
            cat = build(folder, key, ddl)
            catalogs[key] = AnnotatedSnapshot(cat.path, cat.version, cat.counts, cat.schema,
                                              populations=cat.populations, measurements=MEASUREMENTS[key])
        async with ModelClient(ROOT / "backend" / ".env") as model:
            for trial in range(args.trials):
                for case in TRIALS:
                    cat = catalogs[case.db]
                    session = Session(f"{case.session}-{trial}", cat.version, folder / "history.db") if case.session else None
                    budget = Budget()
                    agent = Agent(model, adaptive_registry(cat), adaptive_prompt(cat), budget, session=session)
                    events = []
                    started = monotonic()
                    result = await agent.run(case.question, on_event=events.append)
                    verdict = score(case, result)
                    scores[verdict] += 1
                    record = dict(key=case.key, trial=trial + 1, batch=digest, model=model.chat_model,
                                  budget=asdict(budget), verdict=verdict, status=result.status, reason=result.reason,
                                  tokens=result.usage.total_tokens, seconds=round(monotonic()-started, 3),
                                  turns=result.turns, calls=result.calls, answer=result.answer,
                                  plan_retries=[e.data["code"] for e in events if e.kind == "plan.retry"],
                                  tool_errors=[e.data["summary"] for e in events if e.kind == "tool.failed"],
                                  evidence=[{"name": e["name"], "arguments": e["arguments"], "rows": e["data"]["rows"]}
                                            for e in result.evidence])
                    print(json.dumps(record, ensure_ascii=False), file=out, flush=True)
                    print(trial+1, case.key, verdict, result.reason, result.usage.total_tokens, flush=True)
    print(dict(scores))
    return int(scores["通过"] != len(TRIALS)*args.trials)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", type=Path, default=ROOT / "backend")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--trials", type=int, choices=range(1, 6), default=3)
    sys.exit(asyncio.run(run(parser.parse_args())))
