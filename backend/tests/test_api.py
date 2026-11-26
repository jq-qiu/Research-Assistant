"""离线运行真实调度图、SQLite 和 HTTP 接口，只替换模型回复。"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from app.api.runs import RunManager
from app.runtime.agent import Agent
from app.tools.general import GENERAL_PROMPT, general_registry
from app.tools.tabular import load_csv
from tests.test_general import COMPUTE, END, ORDERS, PROFILE


class BackgroundTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runs = RunManager(self.path)
        self.addAsyncCleanup(self.close_runs)
        registry = general_registry(load_csv(ORDERS), semantic_review=False)
        self.agent = Agent(AsyncMock(), registry, GENERAL_PROMPT, checkpoint_dir=self.path / "checkpoints")
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        replies = iter([PROFILE, COMPUTE, END])

        async def chat(*args, **kwargs):
            self.started.set()
            await self.release.wait()
            return next(replies)

        self.agent.model.chat.side_effect = chat

    async def close_runs(self):
        await self.runs.close()

    async def test_disconnect_replay_two_readers_and_restart(self):
        async with asyncio.timeout(8):
            key = self.runs.start(self.agent, "orders", "统计销售额")["run_id"]
            first = self.runs.subscribe(key)
            await self.started.wait()
            head = [await anext(first) for _ in range(3)]
            self.assertEqual(head[-1].kind, "model.started")
            await first.aclose()
            self.assertEqual(self.runs.get(key)["status"], "running")

            async def read(after):
                return [e async for e in self.runs.subscribe(key, after)]

            reconnect = asyncio.create_task(read(head[-1].seq))
            second = asyncio.create_task(read(0))
            await asyncio.sleep(0)
            self.release.set()
            tail, whole = await asyncio.gather(reconnect, second)
            self.assertEqual(head + tail, whole)
            self.assertEqual([e.seq for e in whole], list(range(1, len(whole) + 1)))
            self.assertEqual({e.run_id for e in whole}, {key})
            self.assertEqual(whole[-1].kind, "run.completed")
            self.assertEqual(whole[-1].data["calls"], 2)
            self.assertIn("华北 181", whole[-1].data["answer"])
            self.assertEqual(whole[-1].data["evidence"][0]["data"]["values"]["华北"], 181)
            await self.runs.close()
            self.runs = RunManager(self.path)
            self.assertEqual(await read(0), whole)
            self.assertEqual(await read(len(whole)), [])
            collision = await self.agent.run("不能覆盖已有任务", run_id=key)
            self.assertEqual(collision.reason, "checkpoint_error")
            with self.assertRaises(ValueError):
                await self.agent.run("不能传入路径", run_id="../test")
            self.assertEqual(self.agent.model.chat.await_count, 3)

    async def test_cancel_before_first_turn_and_during_inference(self):
        early = self.runs.start(self.agent, "orders", "问题")["run_id"]
        self.assertEqual((await self.runs.cancel(early))["status"], "cancelled")
        self.agent.model.chat.assert_not_awaited()
        key = self.runs.start(self.agent, "orders", "问题")["run_id"]
        async with asyncio.timeout(5):
            await self.started.wait()
            await asyncio.gather(self.runs.cancel(key), self.runs.cancel(key))
            kinds = [e.kind async for e in self.runs.subscribe(key)]
        self.assertIn("model.cancelled", kinds)
        self.assertEqual(kinds[-1], "run.cancelled")
        self.assertEqual(kinds.count("run.cancelled"), 1)

    async def test_restart_does_not_retry_until_explicit_resume(self):
        with self.assertRaises(RuntimeError):
            RunManager(self.path)
        key = self.runs.start(self.agent, "orders", "统计销售额")["run_id"]
        async with asyncio.timeout(8):
            await self.started.wait()
            await self.runs.close()
            self.runs = RunManager(self.path)
            run = self.runs.get(key)
            self.assertEqual(run["status"], "interrupted")
            self.assertEqual(self.agent.model.chat.await_count, 1)
            self.release.set()
            self.runs.resume(self.agent, key, "")
            rest = [e async for e in self.runs.subscribe(key, run["last_seq"])]
            self.assertEqual(rest[0].seq, run["last_seq"] + 1)
            self.assertEqual(rest[-1].kind, "run.completed")
