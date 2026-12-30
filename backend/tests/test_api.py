"""离线运行真实调度图、SQLite 和 HTTP 接口，只替换模型回复。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import httpx

from app.api.runs import RunManager
from app.api.server import create_app
from app.models.client import ModelClient, ModelError
from app.runtime.agent import Agent
from app.tools.general import GENERAL_PROMPT, general_registry
from app.tools.tabular import load_csv
from tests.goals import goal
from tests.test_checkpoint import APPROVE
from tests.test_general import COMPUTE, END, ORDERS, PROFILE
from tests.test_olist import APPROVED, TOTAL, fixture
from tests.test_semantic import DRAFT, RATE, request


class BindTests(unittest.TestCase):
    def test_bind_defaults_to_loopback_and_reads_env(self):
        # 默认仍只绑回环；容器通过 INSIGHTAGENT_HOST/PORT 显式放开并校验端口。
        import os
        from unittest.mock import patch
        from app.api.__main__ import bind
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("INSIGHTAGENT_HOST", None)
            os.environ.pop("INSIGHTAGENT_PORT", None)
            self.assertEqual(bind(), ("127.0.0.1", 8000))
        with patch.dict(os.environ, {"INSIGHTAGENT_HOST": "0.0.0.0", "INSIGHTAGENT_PORT": "9000"}):
            self.assertEqual(bind(), ("0.0.0.0", 9000))
        with patch.dict(os.environ, {"INSIGHTAGENT_PORT": "abc"}):
            with self.assertRaises(SystemExit):
                bind()
        with patch.dict(os.environ, {"INSIGHTAGENT_PORT": "70000"}):
            with self.assertRaises(SystemExit):
                bind()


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

    async def test_run_manager_records_created_at_and_migrates_legacy_database(self):
        # 新增列供 --prune 做 TTL 判定；旧库升级时补列，已有记录不会被立即当成过期。
        import sqlite3
        import time
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            db = sqlite3.connect(path / "runs.sqlite3")
            db.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, dataset TEXT NOT NULL, "
                       "question TEXT NOT NULL, status TEXT NOT NULL, last_seq INTEGER NOT NULL)")
            db.execute("INSERT INTO runs VALUES ('r1','segments','q','completed',1)")
            db.commit()
            db.close()
            manager = RunManager(path)
            try:
                row = manager.db.execute("SELECT created_at FROM runs WHERE run_id='r1'").fetchone()
                self.assertAlmostEqual(row[0], time.time(), delta=60)
                fresh = manager.start(self.agent, "orders", "统计销售额")
                self.assertAlmostEqual(manager.get(fresh["run_id"])["created_at"], time.time(), delta=60)
            finally:
                await manager.close()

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


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.chat = self.enterContext(patch.object(ModelClient, "chat", new_callable=AsyncMock))
        self.addAsyncCleanup(self.shutdown)
        await self.connect()

    async def connect(self):
        app = create_app(self.directory, olist_path=self.directory / "olist.sqlite3")
        self.lifespan = app.router.lifespan_context(app)
        await self.lifespan.__aenter__()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000")

    async def shutdown(self):
        await self.client.aclose()
        await self.lifespan.__aexit__(None, None, None)

    async def upload(self, raw, name="月报.csv", mime="text/csv"):
        return await self.client.post("/api/datasets", content=raw, headers={
            "X-File-Name": quote(name), "Content-Type": mime,
        })

    async def test_preview_uses_whole_table_and_survives_restart(self):
        raw = "区域,金额,备注\n" + "华北,12,\n" * 6 + "华南,未确认,已复核\n"
        response = await self.upload(raw.encode("utf-8-sig"))
        self.assertEqual(response.status_code, 201)
        first = response.json()
        self.assertEqual((first["file"], first["count"], len(first["rows"])), ("月报.csv", 7, 6))
        self.assertEqual(first["profile"]["金额"]["kind"], "text")
        self.assertEqual(first["profile"]["备注"]["empty"], 6)
        second = (await self.upload(b"qty\n4")).json()
        self.assertNotEqual(first["id"], second["id"])
        await self.shutdown()
        await self.connect()
        listing = (await self.client.get("/api/datasets")).json()
        self.assertNotIn("rows", next(item for item in listing if item["id"] == first["id"]))
        self.assertEqual((await self.client.get("/api/datasets/" + first["id"])).json(), first)
        self.assertEqual((await self.client.get("/api/datasets/" + second["id"])).json(), second)
        self.chat.assert_not_awaited()

    async def test_invalid_uploads_never_registered(self):
        for raw, name, status in [
            (b"a\n1", "../bad.csv", 422), (b"x\ny", "bad.txt", 422), (b"x\n\xff", "bad.csv", 422),
            (b"x\n\0", "bad.csv", 422), (b"a,a\n1,2", "bad.csv", 422), (b"a,b\n1", "bad.csv", 422),
            (b"x\n" + b"1\n" * 10001, "bad.csv", 422), (b"x" * 1048577, "bad.csv", 413),
        ]:
            with self.subTest(name=name, size=len(raw)):
                self.assertEqual((await self.upload(raw, name)).status_code, status)
        self.assertEqual((await self.upload(b"a\n1", mime="text/plain")).status_code, 415)
        self.assertFalse(any(d.get("uploaded") for d in (await self.client.get("/api/datasets")).json()))
        self.chat.assert_not_awaited()

    async def test_upload_followup_recomputes_and_keeps_context_across_restart(self):
        first = (await self.upload("区域,金额\n甲,10\n乙,20\n".encode())).json()
        other = (await self.upload("区域,金额\n甲,100\n乙,200\n".encode())).json()
        total = request("aggregate_csv", column="金额", operation="sum")
        east = request("aggregate_csv", column="金额", operation="sum", filters={"区域": "乙"})
        self.chat.side_effect = [total, END, APPROVE, east, END, APPROVE, total, END, APPROVE]
        start = await self.client.post("/api/runs", json={"dataset": first["id"], "question": "总金额"})
        path = "/api/runs/" + start.json()["run_id"]
        events, parent = await self.stream(path)
        self.assertEqual(parent["status"], "completed")
        self.assertIn("30", events[-1]["data"]["answer"])
        await self.shutdown()
        await self.connect()
        url = path + "/followup"
        body = {"question": "只看乙呢"}
        self.assertEqual((await self.client.post(url, json=body | {"dataset": other["id"]})).status_code, 422)
        next_run = await self.client.post(url, json=body)
        self.assertEqual(next_run.status_code, 202)
        self.assertEqual((await self.client.post(url, json=body)).status_code, 409)
        tail, child = await self.stream("/api/runs/" + next_run.json()["run_id"])
        self.assertEqual(child["parent_id"], parent["run_id"])
        self.assertEqual(child["session_id"], parent["session_id"])
        self.assertEqual((await self.client.get(path)).json()["next_id"], child["run_id"])
        sessions = (await self.client.get("/api/sessions")).json()
        self.assertEqual(len(sessions), 1)
        self.assertEqual((sessions[0]["run_id"], sessions[0]["latest_id"], sessions[0]["rounds"]),
                         (parent["run_id"], child["run_id"], 2))
        turns = (await self.client.get(path + "/conversation")).json()
        self.assertEqual([t["question"] for t in turns], ["总金额", "只看乙呢"])
        self.assertEqual([t["events"][-1]["data"]["answer"] for t in turns],
                         [events[-1]["data"]["answer"], tail[-1]["data"]["answer"]])
        self.assertTrue(all(t["events"][-1]["seq"] == t["last_seq"] for t in turns))
        self.assertNotEqual(child["run_id"], parent["run_id"])
        self.assertEqual(tail[-1]["data"]["evidence"][0]["data"]["values"], {"总体": 20})
        self.assertEqual(tail[-1]["data"]["calls"], 1)
        prompt = self.chat.await_args_list[3].args[0]
        self.assertEqual([m["content"] for m in prompt[1:]], ["总金额", events[-1]["data"]["answer"], "只看乙呢"])
        separate = await self.client.post("/api/runs", json={"dataset": other["id"], "question": "总金额"})
        result, run = await self.stream("/api/runs/" + separate.json()["run_id"])
        self.assertNotEqual(run["session_id"], parent["session_id"])
        self.assertEqual(len(self.chat.await_args_list[6].args[0]), 2)
        self.assertIn("300", result[-1]["data"]["answer"])
        self.assertEqual((await self.client.delete("/api/datasets/" + first["id"])).status_code, 204)
        self.assertEqual((await self.client.get("/api/datasets/" + first["id"])).status_code, 404)
        self.assertEqual((await self.stream(path))[0], events)
        self.assertEqual((await self.client.get("/api/runs/" + child["run_id"] + "/conversation")).json(), turns)
        self.assertEqual([s["rounds"] for s in (await self.client.get("/api/sessions")).json()], [1, 2])
        self.assertEqual((await self.client.post(url, json=body)).status_code, 404)
        self.assertEqual(self.chat.await_count, 9)

    async def submit(self):
        response = await self.client.post("/api/runs", json={"dataset": "segments", "question": "七月转化率"})
        self.assertEqual(response.status_code, 202)
        return "/api/runs/" + response.json()["run_id"]

    async def stream(self, path, **kwargs):
        async with asyncio.timeout(8):
            response = await self.client.get(path + "/events", **kwargs)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        self.assertIn("event: end", response.text)
        self.assertNotIn("内部推理", response.text)
        self.assertNotIn("私有调用", response.text)
        frames = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
        ids = [int(s[4:]) for s in response.text.splitlines() if s.startswith("id: ")]
        self.assertEqual(ids, [e["seq"] for e in frames[:-1]])
        return frames[:-1], frames[-1]

    async def test_sse_cursors_and_completed_result(self):
        self.chat.side_effect = [goal(), RATE, DRAFT, APPROVE]
        path = await self.submit()
        events, run = await self.stream(path)
        self.assertEqual(run["status"], "completed")
        self.assertIn("4.6%", events[-1]["data"]["answer"])
        self.assertEqual(run, (await self.client.get(path)).json())
        self.assertEqual((await self.client.get("/api/runs")).json(), [run])
        partial, _ = await self.stream(path, params={"after": 2})
        self.assertEqual(partial, events[2:])
        tail, _ = await self.stream(path, params={"after": 1}, headers={"Last-Event-ID": "4"})
        self.assertEqual(tail, events[4:])
        self.assertEqual((await self.client.get(path + "/events?after=9999")).status_code, 409)
        self.assertEqual((await self.client.post(path + "/cancel")).json(), run)
        self.assertEqual((await self.client.post(path + "/resume", json={})).status_code, 409)
        self.assertEqual(self.chat.await_count, 4)

    async def test_needs_input_and_continue(self):
        self.chat.side_effect = [goal("clarify", []), goal(), RATE, DRAFT, APPROVE]
        path = await self.submit()
        head, before = await self.stream(path)
        self.assertEqual(before["status"], "needs_input")
        self.assertEqual((await self.client.post(path + "/resume", json={})).status_code, 409)
        response = await self.client.post(path + "/resume", json={"supplement": "确认是七月整体"})
        self.assertEqual(response.status_code, 202)
        all_events, after = await self.stream(path)
        self.assertEqual(all_events[:len(head)], head)
        self.assertEqual(before["run_id"], after["run_id"])
        self.assertEqual(after["status"], "completed")
        turns = (await self.client.get(path + "/conversation")).json()
        self.assertEqual(len(turns), 1)
        self.assertEqual([e["data"]["supplement"] for e in turns[0]["events"] if e["kind"] == "run.resuming"],
                         ["确认是七月整体"])

    async def test_failed_model_needs_explicit_retry_and_keeps_budget(self):
        self.chat.side_effect = [goal(), ModelError("服务暂不可用"), RATE, DRAFT, APPROVE]
        path = await self.submit()
        events, failed = await self.stream(path)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(events[-1]["data"]["reason"], "model_error")
        self.assertEqual((await self.stream(path))[0], events)
        self.assertEqual(self.chat.await_count, 2)
        self.assertEqual((await self.client.post(path + "/resume", json={})).status_code, 202)
        rest, completed = await self.stream(path, params={"after": failed["last_seq"]})
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(rest[-1]["data"]["turns"], 5)
        self.assertEqual(self.chat.await_count, 5)

    async def test_failed_first_turn_allows_new_question_and_prevents_stale_retry(self):
        self.chat.side_effect = [ModelError("暂不可用"), goal(), RATE, DRAFT, APPROVE]
        path = await self.submit()
        _, failed = await self.stream(path)
        self.assertEqual(failed["status"], "failed")
        body = {"question": "重新统计七月转化率"}
        response = await self.client.post(path + "/followup", json=body)
        self.assertEqual(response.status_code, 202)
        child = response.json()
        self.assertEqual(child["session_id"], failed["session_id"])
        self.assertEqual(child["parent_id"], failed["run_id"])
        self.assertEqual((await self.client.post(path + "/resume", json={})).status_code, 409)
        _, done = await self.stream("/api/runs/" + child["run_id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual((await self.client.post(path + "/followup", json=body)).status_code, 409)
        self.assertEqual((await self.client.post(path + "/resume", json={})).status_code, 409)
        turns = (await self.client.get(path + "/conversation")).json()
        self.assertEqual([r["status"] for r in turns], ["failed", "completed"])
        loaded = next(e for e in turns[-1]["events"] if e["kind"] == "session.loaded")
        self.assertEqual(loaded["data"]["history_pairs"], 0)

    async def test_cancelled_rounds_stay_in_order_after_restart(self):
        started = asyncio.Event()

        async def wait_for_cancel(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.chat.side_effect = wait_for_cancel
        path = await self.submit()
        await asyncio.wait_for(started.wait(), 8)
        body = {"question": "七月转化率"}
        self.assertEqual((await self.client.post(path + "/followup", json=body)).status_code, 409)
        await self.client.post(path + "/cancel")
        _, first = await self.stream(path)
        self.assertEqual(first["status"], "cancelled")
        await self.shutdown()
        await self.connect()
        self.chat.side_effect = [ModelError("暂不可用"), goal(), RATE, DRAFT, APPROVE]
        second = await self.client.post(path + "/followup", json=body)
        self.assertEqual(second.status_code, 202)
        second_path = "/api/runs/" + second.json()["run_id"]
        await self.stream(second_path)
        self.assertEqual((await self.client.post(path + "/followup", json=body)).status_code, 409)
        third = await self.client.post(second_path + "/followup", json=body)
        self.assertEqual(third.status_code, 202)
        await self.stream("/api/runs/" + third.json()["run_id"])
        turns = (await self.client.get(path + "/conversation")).json()
        self.assertEqual([r["status"] for r in turns], ["cancelled", "failed", "completed"])
        self.assertEqual({r["session_id"] for r in turns}, {first["session_id"]})

    async def test_local_olist_available_only_after_import(self):
        body = {"dataset": "olist", "question": "订单支付额多少分？"}
        self.assertEqual((await self.client.post("/api/runs", json=body)).status_code, 422)
        fixture(self.directory / "olist.sqlite3")
        sample = next(d for d in (await self.client.get("/api/datasets")).json() if d["id"] == "olist")
        self.assertEqual(len(sample["questions"]), 14)
        self.assertEqual([q[0] for q in sample["questions"][1:4]],
                         ["调查物流延迟率", "调查 90 天复购率", "调查次月留存率"])
        self.assertEqual(sample["question"], sample["questions"][0][1])
        self.assertEqual(sample["tables"]["orders"]["rows"], 2)
        self.assertNotIn("不应读入原文", str(sample))
        self.chat.side_effect = [request("inspect_tables"), request("execute_sql", sql=TOTAL, purpose="支付合计"),
                                 END, APPROVED]
        response = await self.client.post("/api/runs", json=body)
        events, run = await self.stream("/api/runs/" + response.json()["run_id"])
        self.assertEqual(run["status"], "completed")
        self.assertIn("支付分 340", events[-1]["data"]["answer"])
        self.assertEqual(events[-1]["data"]["evidence"][0]["data"]["sql"], TOTAL)

    async def test_adaptive_olist_session_uses_verified_results_and_replays_followup(self):
        from tests.test_olist import SAMPLE
        from tests.test_rate_memory import FIRST, PLAN, SQL

        body = {"dataset": "olist-rates", "question": FIRST}
        self.assertEqual((await self.client.post("/api/runs", json=body)).status_code, 422)
        fixture(self.directory / "olist.sqlite3",
                orders=SAMPLE["orders"] + "\nc,x,delivered,2018-08-02,,",
                order_items=SAMPLE["order_items"] + "\nc,1,p,s,1.01,0.10")
        datasets = (await self.client.get("/api/datasets")).json()
        self.assertIn("多件", next(t for t in datasets if t["id"] == "olist-rates")["question"])
        self.chat.side_effect = [PLAN, request("compare_rate", sql=SQL), APPROVED,
                                 request("compare_rate", sql=SQL), APPROVED]
        start = await self.client.post("/api/runs", json=body)
        path = "/api/runs/" + start.json()["run_id"]
        events, parent = await self.stream(path)
        self.assertEqual(parent["status"], "completed")
        progress = next(e["data"]["summary"] for e in events if e["kind"] == "tool.succeeded")
        self.assertIn("-100.000 个百分点", progress)
        self.assertIn("停止", progress)
        summary = events[-1]["data"]["evidence"][0]["data"]
        self.assertEqual(summary["hit_check"]["field"], "order_totals.items")
        self.assertEqual(summary["hit_definition"], "商品件数大于1件")
        await self.shutdown()
        await self.connect()
        child = (await self.client.post(path + "/followup", json={"question": "同口径再算一次"})).json()
        self.assertEqual((child["dataset"], child["session_id"]), ("olist-rates", parent["session_id"]))
        tail, done = await self.stream("/api/runs/" + child["run_id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(tail[-1]["data"]["answer"], events[-1]["data"]["answer"])
        self.assertEqual(tail[-1]["data"]["calls"], 1)

    async def test_adaptive_state_code_reply_uses_the_same_run_and_keeps_probe_choice(self):
        from tests.test_olist import SAMPLE
        from tests.test_rate_memory import FIRST, PLAN, SQL, STATE_SQL

        fixture(self.directory / "olist.sqlite3",
                orders=SAMPLE["orders"] + "\nc,x,delivered,2018-08-02,,",
                order_items=SAMPLE["order_items"] + "\nc,1,p,s,1.01,0.10")
        self.chat.side_effect = [PLAN, request("compare_rate", sql=SQL), APPROVED,
                                 request("compare_rate", sql=STATE_SQL), APPROVED]
        start = await self.client.post("/api/runs", json={"dataset": "olist-rates", "question": FIRST})
        path = "/api/runs/" + start.json()["run_id"]
        await self.stream(path)
        follow = await self.client.post(path + "/followup", json={"question": "只看买家州为广东，不用复查"})
        child = follow.json()
        child_path = "/api/runs/" + child["run_id"]
        _, pending = await self.stream(child_path)
        self.assertEqual(pending["status"], "needs_input")
        self.assertEqual(self.chat.await_count, 3)
        response = await self.client.post(child_path + "/resume", json={"supplement": "SP"})
        self.assertEqual(response.status_code, 202)
        events, done = await self.stream(child_path)
        self.assertEqual((done["run_id"], done["status"]), (child["run_id"], "completed"))
        sample = events[-1]["data"]["evidence"][0]["data"]
        self.assertIn("买家州 SP", sample["population"]["definition"])
        self.assertFalse(sample["probe_required"])
        self.assertEqual(self.chat.await_count, 5)

    async def test_offline_demo_uses_fixed_question_and_real_tools(self):
        self.assertEqual((await self.client.get("/")).status_code, 200)
        samples = (await self.client.get("/api/datasets")).json()
        demo = next(r for r in samples if r["id"] == "demo")
        self.assertEqual(demo["file"], "segments.csv")
        invalid = await self.client.post("/api/runs", json={"dataset": "demo", "question": "其他问题"})
        self.assertEqual(invalid.status_code, 422)
        result = await self.client.post("/api/runs", json={"dataset": "demo", "question": demo["question"]})
        events, run = await self.stream("/api/runs/" + result.json()["run_id"])
        self.assertEqual(run["status"], "completed")
        self.assertIn("plan.revised", [e["kind"] for e in events])
        self.assertEqual(events[-1]["data"]["evidence"][-1]["data"]["mix_pp"], -4.8)
        again = await self.client.post("/api/runs", json={"dataset": "demo", "question": demo["question"]})
        await self.stream("/api/runs/" + again.json()["run_id"])
        self.assertEqual([s["rounds"] for s in (await self.client.get("/api/sessions")).json()], [1, 1])
        self.assertEqual(len((await self.client.get("/api/runs/" + run["run_id"] + "/conversation")).json()), 1)
        self.chat.assert_not_awaited()

    async def test_reject_unknown_ids_paths_and_cross_origin(self):
        path = "/api/runs/unknown"
        for url in [path, path + "/events", path + "/conversation"]:
            self.assertEqual((await self.client.get(url)).status_code, 404)
        for dataset, question in [("../../.env", "测试"), ("orders", "  ")]:
            response = await self.client.post("/api/runs", json={"dataset": dataset, "question": question})
            self.assertEqual(response.status_code, 422)
        for header in [{"Origin": "https://example.org"}, {"Host": "example.org"}]:
            response = await self.client.post("/api/runs", headers=header,
                                              json={"dataset": "orders", "question": "测试"})
            self.assertEqual(response.status_code, 403)
        self.chat.assert_not_awaited()
