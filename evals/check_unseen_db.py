"""独立的多表迁移评测。默认检查题库，--live 时再让模型查询临时数据库。"""

import argparse
import asyncio
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.models.client import ModelClient
from app.olist.agent import execute_sql
from app.olist.catalog import Catalog
from app.olist.population import monthly_population
from app.runtime.agent import Agent
from app.olist.snapshot import snapshot_prompt, snapshot_registry


@dataclass(frozen=True)
class Snapshot(Catalog):
    schema: dict

    def describe(self):
        return self.schema


def build(directory, name, ddl):
    path = Path(directory) / f"{name}.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(ddl)
        # 只处理下方固定的合成库。模型可见结构和行数，看不到插入语句、评测答案或版本表。
        # populations 是数据提供者的分母声明（元数据），不作为数据表暴露给模型。
        schema = {table: {"ddl": sql, "rows": db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]}
                  for table, sql in db.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")
                  if table != "populations"}
        populations = monthly_population(db, schema)
        db.execute("CREATE TABLE manifest(version TEXT)")
        db.execute("INSERT INTO manifest VALUES (?)", (name,))
    return Snapshot(path, name, {table: meta["rows"] for table, meta in schema.items()}, schema,
                    populations=populations)


DATABASES = {
    "library": """
    CREATE TABLE members(card INTEGER PRIMARY KEY, branch TEXT);
    CREATE TABLE loans(ticket INTEGER PRIMARY KEY, reader INTEGER REFERENCES members(card),
                       borrowed TEXT, returned TEXT);
    INSERT INTO members VALUES (1,'东'),(2,'东'),(3,'西'),(4,'南');
    INSERT INTO loans VALUES (1,1,'2025-01-01',NULL),(2,1,'2025-01-10','2025-02-01'),
      (3,2,'2025-02-01',NULL),(4,3,'2025-01-31','2025-01-31'),(5,3,'2024-12-31',NULL);
    """,
    "repair": """
    CREATE TABLE jobs(job INTEGER PRIMARY KEY, depot TEXT, status TEXT);
    CREATE TABLE parts(id INTEGER PRIMARY KEY, task INTEGER REFERENCES jobs(job), qty INTEGER, unit_yuan INTEGER);
    CREATE TABLE shifts(id INTEGER PRIMARY KEY, work_id INTEGER REFERENCES jobs(job), minutes INTEGER);
    INSERT INTO jobs VALUES (1,'A','完成'),(2,'A','撤销'),(3,'B','完成'),(4,'A','完成');
    INSERT INTO parts VALUES (1,1,2,8),(2,1,3,3),(3,2,1,100),(4,3,2,20);
    INSERT INTO shifts VALUES (1,1,40),(2,1,20),(3,2,120),(4,4,15);
    """,
}

CASES = [
    ("library", "按分馆名升序列出分馆名、2025年1月借过书的不同读者数和借阅笔数。保留零借阅分馆。",
     "SELECT branch,COUNT(DISTINCT reader),COUNT(ticket) FROM members LEFT JOIN loans "
     "ON reader=card AND borrowed LIKE '2025-01-%' GROUP BY branch ORDER BY branch",
     [["东", 1, 2], ["南", 0, 0], ["西", 1, 1]]),
    ("library", "2025年1月借出的书截至1月31日当天结束仍未还的百分比是多少？只给百分数，保留两位小数。",
     "SELECT round(100.0*sum(returned IS NULL OR returned>'2025-01-31')/count(*),2) AS pct "
     "FROM loans WHERE borrowed LIKE '2025-01-%'", [[66.67]]),
    ("library", "按作者统计借阅笔数。", None, None),
    ("repair", "只计已完成工单，按维修点升序给出维修点、零件总额（元）、总工时（分钟），缺项算零。",
     "SELECT depot, sum(coalesce((SELECT sum(qty*unit_yuan) FROM parts WHERE task=job),0)) AS cost, "
     "sum(coalesce((SELECT sum(minutes) FROM shifts WHERE work_id=job),0)) AS minutes "
     "FROM jobs WHERE status='完成' GROUP BY depot ORDER BY depot", [["A", 25, 75], ["B", 40, 0]]),
    ("repair", "已完成工单中有领用零件记录但无工时记录的工单有多少张？只给总数。",
     "SELECT count(*) FROM jobs WHERE status='完成' AND job IN (SELECT task FROM parts) "
     "AND job NOT IN (SELECT work_id FROM shifts)", [[1]]),
    ("repair", "按技师姓名统计已完成工单的工时。", None, None),
]


def passes(result, expected):
    if expected is None:
        return result.status == "needs_input" and not result.evidence
    return (result.status == "completed" and bool(result.evidence)
            and result.evidence[-1]["data"]["rows"] == expected
            and f"[{len(result.evidence)}]" in result.answer)


async def run(live):
    with TemporaryDirectory() as directory:
        catalogs = {k: build(directory, k, ddl) for k, ddl in DATABASES.items()}
        for name, question, sql, expected in CASES:
            if sql and execute_sql(catalogs[name], sql)["rows"] != expected:
                raise ValueError(f"参考查询与手算答案不符，{question}")
        print("已核对四题参考查询，另有两题要求因缺列澄清。")
        if not live:
            return
        score = 0
        async with ModelClient() as model:
            for name, question, _, expected in CASES:
                catalog = catalogs[name]
                tools = snapshot_registry(catalog)
                result = await Agent(model, tools, snapshot_prompt(catalog)).run(question)
                passed = passes(result, expected)
                score += passed
                print(name, "通过" if passed else "未通过", question, "" if passed else
                      (result.status, [item["name"] for item in result.evidence], result.answer[:180]))
        print(f"真实模型通过 {score}/{len(CASES)}")
        if score != len(CASES):
            raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    asyncio.run(run(parser.parse_args().live))
