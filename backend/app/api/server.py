"""本机数据工作台。分析请求只引用样例或已上传的数据编号。"""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, ConfigDict, Field

from app.memory.session import Session
from app.models.client import ModelClient
from app.olist.agent import PROMPT as OLIST_PROMPT, olist_registry
from app.olist.adaptive import adaptive_prompt, adaptive_registry
from app.olist.catalog import DATABASE, load_catalog
from app.olist.questions import INVESTIGATIONS, QUESTIONS, RATE_QUESTIONS
from app.olist.sales import EXAMPLE
from app.runtime.agent import Agent
from app.tools.analysis import load_table
from app.tools.data_tools import SYSTEM_PROMPT, data_registry
from app.tools.general import GENERAL_PROMPT, general_registry
from app.tools.tabular import load_csv

from .assets import WorkbenchFiles
from .datasets import Uploads, describe, read_upload
from .demo import OfflineDemo
from .runs import Conflict, RunManager


ROOT = Path(__file__).resolve().parents[3]
DATASETS = {
    "segments": ("访客转化", "为什么 7 月新老访客的转化率都提高了，整体转化率却比 6 月低？"),
    "orders": ("订单销售", "按区域计算已支付订单的销售额，前两名合计占比是多少？"),
    "delivery": ("物流时效", "对已签收的运单，提前到达按零逾期计算，平均逾期多少小时？"),
    "tickets": ("客服工单", "已结单的工单中，数量最多的三类合计占比是多少？"),
    "inspection": ("车间质检", "按车间汇总合格数和抽检数，再计算各车间的合格率。"),
}
DATASETS["demo"] = ("离线演示", DATASETS["segments"][1])


def sample_path(dataset: str) -> Path:
    if dataset not in DATASETS:
        raise HTTPException(422, "请选择已有样例")
    name = "segments" if dataset == "demo" else dataset
    return ROOT / "examples" / f"{name}.csv"


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000)


class Submission(Question):
    dataset: str


class Continuation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    supplement: str = Field(default="", max_length=2000)


async def local_request(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if request.url.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise HTTPException(403, "仅允许本机访问")
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "仅允许同源请求")


def create_app(directory: Path = ROOT / ".insightagent" / "web", *, olist_path: Path = DATABASE) -> FastAPI:
    runs: RunManager
    model: ModelClient
    uploads: Uploads

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal runs, model, uploads
        async with ModelClient() as model:
            runs = RunManager(directory)
            try:
                uploads = Uploads(runs.db)
                yield
            finally:
                await runs.close()

    app = FastAPI(title="InsightAgent", lifespan=lifespan, dependencies=[Depends(local_request)],
                  docs_url=None, redoc_url=None)

    def make_agent(dataset: str, session_id: str | None) -> Agent:
        checkpoints = directory / "checkpoints"
        if dataset == "demo":
            registry = data_registry(load_table(sample_path(dataset)), semantic_review=False)
            return Agent(OfflineDemo(), registry, SYSTEM_PROMPT, checkpoint_dir=checkpoints)
        if dataset in {"olist", "olist-rates"}:
            try:
                catalog = load_catalog(olist_path)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            if dataset == "olist-rates":
                registry, prompt = adaptive_registry(catalog), adaptive_prompt(catalog)
            else:
                registry, prompt = olist_registry(catalog), OLIST_PROMPT
        elif dataset == "segments":
            registry, prompt = data_registry(load_table(sample_path(dataset))), SYSTEM_PROMPT
        else:
            if re.fullmatch("[a-f0-9]{32}", dataset):
                _, table = uploads.load(dataset)
            else:
                table = load_csv(sample_path(dataset))
            registry, prompt = general_registry(table), GENERAL_PROMPT
        session = Session(session_id, registry.dataset_version, directory / "sessions.sqlite3") if session_id else None
        return Agent(model, registry, prompt, session=session, checkpoint_dir=checkpoints)

    @app.exception_handler(Conflict)
    async def conflict(request: Request, exc: Conflict):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/api/datasets")
    async def datasets():
        samples = []
        for key, (name, question) in DATASETS.items():
            path = sample_path(key)
            samples.append({"id": key, "file": path.name, "name": name, "question": question,
                            **describe(load_csv(path))})
        if olist_path.is_file():
            try:
                catalog = load_catalog(olist_path)
            except ValueError:
                # 单独的分析库不可用时仍保留 CSV 工作台。
                pass
            else:
                samples.append({"id": "olist", "file": "Olist · 数据字典", "name": "Olist 电商多表",
                                "question": EXAMPLE,
                                "questions": [("自主调查销售降幅", EXAMPLE), *INVESTIGATIONS, *QUESTIONS.values()],
                                "tables": catalog.describe(), "version": catalog.version})
                samples.append({"id": "olist-rates", "file": "Olist · 数据字典", "name": "Olist 两期比率调查",
                                "question": RATE_QUESTIONS[0][1], "questions": RATE_QUESTIONS,
                                "intro": "比较两个自然月的订单占比，按指定分组调查，按需剔除重点组复查。"
                                         "支持原会话继续修改月份和买家州。自定义指标仍属实验功能。",
                                "tables": catalog.describe(), "version": catalog.version})
        return samples + uploads.recent()

    @app.post("/api/datasets", status_code=201)
    async def upload(request: Request):
        name, raw = await read_upload(request)
        return uploads.save(name, raw)

    @app.get("/api/datasets/{dataset_id}")
    async def preview(dataset_id: str):
        name, table = uploads.load(dataset_id)
        return uploads.info(dataset_id, name) | describe(table)

    @app.delete("/api/datasets/{dataset_id}", status_code=204)
    async def remove(dataset_id: str):
        uploads.remove(dataset_id)

    @app.get("/api/runs")
    async def recent():
        return runs.recent()

    @app.get("/api/sessions")
    async def sessions():
        return runs.sessions()

    @app.post("/api/runs", status_code=202)
    async def start(body: Submission):
        if body.dataset == "demo" and body.question != DATASETS["demo"][1]:
            raise HTTPException(422, "离线演示仅支持预设的转化率问题")
        return runs.start(make_agent(body.dataset, uuid4().hex), body.dataset, body.question)

    @app.get("/api/runs/{run_id}")
    async def lookup(run_id: str):
        try:
            return runs.get(run_id)
        except KeyError:
            raise HTTPException(404, "找不到任务") from None

    @app.get("/api/runs/{run_id}/conversation")
    async def conversation(run_id: str):
        return runs.conversation(await lookup(run_id))

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel(run_id: str):
        await lookup(run_id)
        return await runs.cancel(run_id)

    @app.post("/api/runs/{run_id}/resume", status_code=202)
    async def resume(run_id: str, body: Continuation):
        run = await lookup(run_id)
        return runs.resume(make_agent(run["dataset"], run["session_id"]), run_id, body.supplement)

    @app.post("/api/runs/{run_id}/followup", status_code=202)
    async def followup(run_id: str, body: Question):
        parent = await lookup(run_id)
        if not parent["session_id"]:
            raise Conflict("该任务没有可延续的会话，请新建分析。")
        agent = make_agent(parent["dataset"], parent["session_id"])
        return runs.start(agent, parent["dataset"], body.question, parent_id=run_id)

    async def cursor(run_id: str, after: Annotated[int, Query(ge=0)] = 0,
                     last_event_id: Annotated[int | None, Header(ge=0)] = None) -> int:
        # 在发送 SSE 响应头之前检查游标，避免把错误伪装成成功的空流。
        run = await lookup(run_id)
        position = after if last_event_id is None else last_event_id
        if position > run["last_seq"]:
            raise Conflict("事件序号超出范围，请从头读取。")
        return position

    @app.get("/api/runs/{run_id}/events", response_class=EventSourceResponse)
    async def events(run_id: str, position: Annotated[int, Depends(cursor)]) -> AsyncIterator[ServerSentEvent]:
        async for event in runs.subscribe(run_id, position):
            yield ServerSentEvent(id=str(event.seq), data=asdict(event))
        # 一次回放中可能包含历史暂停通知。单独通知本轮流已结束，阻止浏览器自动重连。
        yield ServerSentEvent(event="end", data=runs.get(run_id))

    app.mount("/", WorkbenchFiles(directory=ROOT / "frontend" / "dist", html=True))
    return app
