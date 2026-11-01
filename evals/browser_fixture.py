"""隔离浏览器回归服务。脚本模型配合真实工作台、数据工具、检查点和事件流。"""

import asyncio
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import uvicorn
from starlette.responses import HTMLResponse, Response

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.api.server import create_app
from app.models.client import ModelClient, ModelError
from tests.goals import goal
from tests.test_checkpoint import APPROVE
from tests.test_semantic import DRAFT, RATE
from tests.test_adaptive_coverage import window_case
from tests.test_olist import APPROVED
from tests.test_semantic import request


def fixture(directory, *, window=False):
    if window:
        catalog, _, sample = window_case(directory)
        app = create_app(directory / "web", olist_path=catalog.path)
        task = sample.model_dump(exclude={"sql"})
        replies = iter([{"content": json.dumps({"decision": "approve", "task": task})},
                        request("compare_rate", sql=sample.sql), APPROVED])
    else:
        app = create_app(directory, olist_path=directory / "empty.db")
        replies = iter([goal(), RATE, DRAFT, APPROVE])
    cut = False
    resumed = False

    async def chat(self, messages, **kwargs):
        prompt = messages[-1]["content"]
        if "等待取消" in prompt:
            await asyncio.Event().wait()
        if "模拟失败" in prompt:
            raise ModelError("回归测试模拟模型中断")
        return next(replies)

    async def serve(scope, receive, send):
        nonlocal cut, resumed
        if scope["type"] == "http":
            path = scope["path"]
            if path == "/previous":
                return await HTMLResponse('<body><script src="/previous.js"></script></body>')(scope, receive, send)
            if path == "/previous.js":
                legacy = Response('document.body.innerText="legacy-script"', media_type="text/javascript",
                                  headers={"Cache-Control": "max-age=3600"})
                return await legacy(scope, receive, send)
            if path == "/reconnected":
                return await Response("yes" if resumed else "no")(scope, receive, send)
            if path.endswith("/events"):
                if b"last-event-id" in dict(scope["headers"]):
                    resumed = True
                if not cut:
                    # 只截断第一次请求，浏览器须自行带着最后收到的编号重连。
                    async def interrupt(message):
                        nonlocal cut
                        if cut:
                            return
                        if message["type"] == "http.response.body" and b"id:" in message.get("body", b""):
                            cut = True
                            message = {**message, "more_body": False}
                        await send(message)
                    return await app(scope, receive, interrupt)
        return await app(scope, receive, send)

    return serve, chat


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", action="store_true", help="测试整月和共同窗口趋势反转")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        service, scripted = fixture(Path(folder), window=args.window)
        with patch.object(ModelClient, "chat", scripted):
            uvicorn.run(service, host="127.0.0.1", port=18747)
