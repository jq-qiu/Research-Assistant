"""同题同模型的独立迁移评测。参考计数和分组只供评分使用。"""

import argparse
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from holdout_cases import COUNTS, GROUPS, SCHEMAS, TRIALS


ROOT = Path(__file__).resolve().parents[1]


def score(case, result, *, counts=COUNTS, groups=GROUPS):
    if result.status == "needs_input":
        return "通过" if case.missing and case.missing in result.answer and not result.evidence else "澄清错误"
    if result.status != "completed":
        return "执行失败"
    if case.missing:
        return "澄清错误"
    cases = result.evidence
    start = max((i for i, e in enumerate(cases) if e["name"] == "compare_rate"), default=-1)
    if start < 0:
        return "执行失败"
    sample = cases[start]
    args = sample["arguments"]
    months = list(case.periods)
    if args["direction"] != case.direction or args["periods"] != months:
        return "理解错误"
    old, new = [counts[case.db][m] for m in months]
    raw = [[month, 4, sum(hits)] for month, hits in zip(months, (old, new), strict=True)]
    if [r[:3] for r in sample["data"]["rows"]] != raw:
        return "计算错误"
    delta = 25 * (sum(new) - sum(old))
    if f"变化 {delta:+.3f} 个百分点。[{start+1}]" not in result.answer:
        return "计算错误"
    for month, n, hits in raw:
        if f"期次 {month} · 样本数 {n} · 命中数 {hits} " not in result.answer:
            return "计算错误"
    confirmed = (delta > 0) if case.direction == "up" else (delta < 0)
    tail = cases[start+1:]
    if not confirmed:
        return "通过" if not tail and "未出现预期的" in result.answer else "理解错误"
    if len(tail) != 1 or tail[0]["name"] != "test_factor" or tail[0]["arguments"]["sample_id"] != start+1:
        return "理解错误"
    expected = sorted([label, 2, old[i], 2, new[i]] for i, label in enumerate(groups[case.db]))
    if sorted(tail[0]["data"]["rows"]) != expected or f"[{start+2}]" not in result.answer:
        return "计算错误"
    return "通过"


async def run(args):
    # 旧版从 git archive 导出的独立代码目录加载，共用当前环境的依赖和本机客户端配置。
    sys.path.insert(0, str(args.backend.resolve()))
    from app.memory.session import Session
    from app.models.client import ModelClient
    from app.olist.adaptive import adaptive_prompt, adaptive_registry
    from app.runtime.agent import Agent
    from check_unseen_db import build

    digest = hashlib.sha256(Path(__file__).with_name("holdout_cases.py").read_bytes()).hexdigest()
    scores = Counter()
    with TemporaryDirectory() as temp, args.out.open("x", encoding="utf-8") as out:
        folder = Path(temp)
        catalogs = {key: build(folder, key, ddl) for key, ddl in SCHEMAS.items()}
        async with ModelClient(ROOT / "backend" / ".env") as model:
            for case in TRIALS:
                cat = catalogs[case.db]
                session = Session(case.session, cat.version, folder / "history.db") if case.session else None
                agent = Agent(model, adaptive_registry(cat), adaptive_prompt(cat), session=session)
                events = []
                result = await agent.run(case.question, on_event=events.append)
                verdict = score(case, result)
                scores[verdict] += 1
                record = dict(key=case.key, batch=digest, model=model.chat_model, verdict=verdict,
                              status=result.status, reason=result.reason, tokens=result.usage.total_tokens,
                              turns=result.turns, calls=result.calls, answer=result.answer,
                              plan_retries=[e.data["code"] for e in events if e.kind == "plan.retry"],
                              tool_errors=[{"code": e.data["code"], "summary": e.data["summary"]}
                                           for e in events if e.kind == "tool.failed"],
                              rejected=[e.data["code"] for e in events if e.kind == "verification.failed"],
                              evidence=[{"name": e["name"], "arguments": e["arguments"], "rows": e["data"]["rows"]}
                                        for e in result.evidence])
                print(json.dumps(record, ensure_ascii=False), file=out, flush=True)
                print(case.key, verdict, result.reason, result.usage.total_tokens, flush=True)
    print(dict(scores))
    return int(scores["通过"] != len(TRIALS))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", type=Path, default=ROOT / "backend")
    parser.add_argument("--out", required=True, type=Path)
    sys.exit(asyncio.run(run(parser.parse_args())))
