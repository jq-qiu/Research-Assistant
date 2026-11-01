"""已登记的指标按可信字段和单位取证，等价写法通过，错误来源和边界被拒绝。"""

from contextlib import closing
from copy import deepcopy
import sqlite3
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch
import sys

from app.memory.session import Session
from app.olist.adaptive import adaptive_prompt, adaptive_registry, verify
from app.olist.experiments import Sample, experiment_tools
from app.runtime.agent import Agent
from app.runtime.budget import Budget
from app.tools.base import EvidenceContext, NeedsInput, ToolError
from tests.test_olist import APPROVED
from tests.test_semantic import request

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from check_unseen_db import build
from reliability_cases import MEASUREMENTS, SCHEMAS, SLOW


TASK = dict(metric="首次响应超时占比", direction="up", periods=["2026-05", "2026-06"],
            axes=["团队"], axis_columns=["team"], hit_definition="首次响应时长严格超过2分钟")
QUESTION = "2026年6月比2026年5月上升了吗？" + SLOW
SQL = "SELECT t.opened_month AS period,t.id AS entity,t.response_seconds>120 AS hit,t.team AS a FROM ticket t"


class MeasurementTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.catalog = self.catalog_for("support")
        self.compare = experiment_tools(self.catalog)[0]

    def catalog_for(self, name):
        return replace(build(self.folder, name, SCHEMAS[name]), measurements=MEASUREMENTS[name])

    async def compare_sql(self, sql, **changes):
        task = Sample(**{**TASK, **changes, "sql": sql})
        return await self.compare.handler(task, EvidenceContext(QUESTION, ()))

    async def test_equivalent_unit_expressions_have_the_same_per_entity_result(self):
        for expression in ("t.response_seconds>120", "t.response_seconds/60.0>2",
                           "CAST(t.response_seconds AS REAL)/60>2",
                           "2 < t.response_seconds*(1.0/60)", "T.response_seconds>120"):
            with self.subTest(expression=expression):
                result = await self.compare_sql(SQL.replace("t.response_seconds>120", expression))
                self.assertEqual([r[:3] for r in result.data["rows"]], [["2026-05", 4, 1], ["2026-06", 4, 3]])
                self.assertEqual([r[-1] for r in result.data["rows"]], [0, 0])
                self.assertEqual(result.data["measurement_check"]["unit"], "秒")

    async def test_wrong_field_unit_boundary_and_disguised_alias_are_rejected_before_execution(self):
        bad = [SQL.replace("response_seconds", "resolution_seconds"),
               SQL.replace(">120", ">2"), SQL.replace(">120", ">=120"),
               SQL.replace("t.response_seconds>120", "t.response_seconds/60>2"),
               SQL.replace("t.response_seconds>120", "0.25 < t.response_seconds/3600.0"),
               SQL.replace("FROM ticket t", "FROM (SELECT id,opened_month,team,resolution_seconds AS response_seconds FROM ticket) t")]
        with patch("app.olist.experiments.execute_sql") as run:
            for sql in bad:
                with self.subTest(sql=sql), self.assertRaises(ToolError):
                    await self.compare_sql(sql)
            run.assert_not_called()

    async def test_lineage_distinguishes_renaming_from_replacing_a_column(self):
        source = """WITH raw AS (SELECT id, opened_month, team, response_seconds AS elapsed FROM ticket),
                    named AS (SELECT id, opened_month, team, elapsed AS duration FROM raw)
                    SELECT opened_month AS period,id AS entity,duration>120 AS hit,team AS a FROM named"""
        for expression in ["resolution_seconds", "response_seconds + 1", "MAX(response_seconds)"]:
            with self.subTest(expression=expression), patch("app.olist.experiments.execute_sql") as run:
                with self.assertRaises(ToolError):
                    await self.compare_sql(source.replace("response_seconds", expression))
                run.assert_not_called()
        result = await self.compare_sql(source)
        self.assertEqual([r[2] for r in result.data["rows"]], [1, 3])
        self.assertEqual(result.data["measurement_check"]["field"], "ticket.response_seconds")

    async def test_lineage_resolves_unique_columns_but_blocks_ambiguous_joins(self):
        unqualified = SQL.replace("t.response_seconds", "response_seconds")
        with patch("app.olist.experiments.execute_sql") as run, self.assertRaises(ToolError):
            await self.compare_sql(unqualified + " JOIN ticket other ON t.id=other.id")
        run.assert_not_called()
        result = await self.compare_sql(unqualified + " JOIN (SELECT id FROM ticket) other ON t.id=other.id")
        self.assertEqual([r[2] for r in result.data["rows"]], [1, 3])

    async def test_a_wrong_join_cannot_swap_hits_when_group_totals_stay_equal(self):
        wrong = ("SELECT t.opened_month AS period,t.id AS entity,u.response_seconds>120 AS hit,t.team AS a "
                 "FROM ticket t JOIN ticket u ON u.id=CASE t.id WHEN 3 THEN 4 WHEN 4 THEN 3 ELSE t.id END")
        with self.assertRaisesRegex(ToolError, "逐对象"):
            await self.compare_sql(wrong)

    async def test_currency_conversion_and_quantity_use_the_registered_source(self):
        task = Sample(**{**TASK, "metric": "高费用工单占比", "hit_definition": "处理费用严格超过50元", "sql":
            SQL.replace("t.response_seconds>120", "t.cost_cents>5000")})
        result = await self.compare.handler(task, EvidenceContext("处理费用严格超过50元", ()))
        self.assertEqual([r[2] for r in result.data["rows"]], [1, 3])
        with self.assertRaises(NeedsInput):
            await self.compare.handler(task, EvidenceContext("处理费用严格超过50雷亚尔", ()))
        warehouse = self.catalog_for("warehouse")
        query = """SELECT p.shipped_month AS period,p.parcel_id AS entity,t.item_units>1 AS hit,p.depot AS a
            FROM parcel p JOIN parcel_totals t USING(parcel_id)"""
        spec = Sample(**{**TASK, "metric": "多件包裹占比", "hit_definition": "包裹商品件数严格大于1件",
                         "axes": ["仓库"], "axis_columns": ["depot"], "sql": query})
        result = await experiment_tools(warehouse)[0].handler(spec, EvidenceContext("包裹商品件数严格大于1件", ()))
        self.assertEqual([r[2] for r in result.data["rows"]], [1, 3])

    async def test_unknown_stored_unit_requires_clarification_before_query(self):
        catalog = self.catalog_for("opaque")
        ask = AsyncMock(return_value=json.dumps({"decision": "approve", "task": TASK}))
        with patch("app.olist.experiments.execute_sql") as run, self.assertRaisesRegex(NeedsInput, "单位"):
            await adaptive_registry(catalog).planner(QUESTION, [], {}, ask)
        run.assert_not_called()

    async def test_new_domain_uses_only_catalog_definitions(self):
        # 新库的实体、列名和单位都不同，并包含与样本列同名的原始字段。
        db = build(self.folder, "media", """
            CREATE TABLE playback(entity INTEGER PRIMARY KEY, month TEXT, platform TEXT, buffering INTEGER, hit INTEGER);
            INSERT INTO playback VALUES (1,'2026-05','网页',15,1),(2,'2026-06','网页',16,0);
        """)
        catalog = replace(db, measurements={"pause": dict(label="卡顿时长", table="playback", entity="entity",
                          column="buffering", unit="分钟", terms=("卡顿时间",))})
        metric = "卡顿时长超过0.25小时"
        sql = "SELECT month AS period,entity AS entity,buffering>15 AS hit,platform AS a FROM playback"
        spec = Sample(**{**TASK, "metric": "长卡顿占比", "hit_definition": metric, "axes": ["平台"],
                         "axis_columns": ["platform"], "sql": sql})
        compare = experiment_tools(catalog)[0]
        result = await compare.handler(spec, EvidenceContext(metric, ()))
        self.assertEqual([row[2] for row in result.data["rows"]], [0, 1])
        self.assertEqual(result.data["measurement_check"]["condition"], "> 15")
        for wrong in ("buffering>0.25", "hit>15"):
            # 即使模型只摘录门槛，仍须核对题面紧邻门槛的字段。
            altered = spec.model_copy(update={"sql": sql.replace("buffering>15", wrong), "hit_definition": "超过0.25小时"})
            with self.subTest(wrong=wrong), self.assertRaises(ToolError):
                await compare.handler(altered, EvidenceContext(metric, ()))

    async def test_changed_definition_cannot_be_inherited_silently(self):
        plan = json.dumps({"decision": "approve", "task": TASK})
        registry = adaptive_registry(self.catalog)
        scope = await registry.planner(QUESTION, [], {}, AsyncMock(return_value=plan))
        result = await self.compare_sql(SQL)
        memory = registry.remember(scope, [{"name": "compare_rate", "data": result.data}])
        for changes in ({"unit": "分钟"}, {"column": "resolution_seconds"}):
            definitions = deepcopy(self.catalog.measurements)
            definitions["response"].update(changes)
            changed = adaptive_registry(replace(self.catalog, measurements=definitions))
            with self.subTest(changes=changes), self.assertRaisesRegex(NeedsInput, "已变化"):
                await changed.planner("反过来比较", [], memory, AsyncMock())
            new_scope = await changed.planner(QUESTION, [], memory, AsyncMock(return_value=plan))
            self.assertNotEqual(new_scope["measurement_check"], memory["measurement_check"])
        self.assertEqual(memory["measurement_check"]["unit"], "秒")

    async def test_long_session_recalculates_inherited_units_and_report_evidence(self):
        registry = adaptive_registry(self.catalog)
        session = Session("单位继承", registry.dataset_version, self.folder / "history.db")
        model = AsyncMock()
        agent = Agent(model, registry, adaptive_prompt(self.catalog), Budget(max_history_chars=20), session=session)
        model.chat.side_effect = [dict(content=json.dumps({"decision": "approve", "task": TASK})),
                                 request("compare_rate", sql=SQL),
                                 request("test_factor", sample_id=1, axis="a", hypothesis="within"),
                                 {"content": "完成"}, APPROVED]
        first = await agent.run(QUESTION)
        self.assertEqual(first.status, "completed", first.answer)
        for _ in range(5):
            model.chat.side_effect = [request("compare_rate", sql=SQL), APPROVED]
            reversed_run = await agent.run("反过来比较")
            self.assertEqual(reversed_run.status, "completed", reversed_run.answer)
            self.assertIn("变化 -50.000 个百分点", reversed_run.answer)
            model.chat.side_effect = [request("compare_rate", sql=SQL),
                                     request("test_factor", sample_id=1, axis="a", hypothesis="within"),
                                     {"content": "完成"}, APPROVED]
            forward = await agent.run("反过来比较")
            self.assertEqual(forward.status, "completed", forward.answer)
        scope = await registry.planner("再算一次", [], session.read(1)[2], AsyncMock())
        broken = deepcopy(forward.evidence)
        broken[0]["data"]["measurement_check"]["field"] = "ticket.resolution_seconds"
        self.assertEqual(verify(scope, broken, set()).code, "invalid_sample")

    async def test_registered_detail_audit_makes_hit_check_independent(self):
        # 登记 audit 指向原始明细表时，命中条件逐单复算来自与查询不同的数据源。
        catalog = replace(build(self.folder, "auditdb", """
            CREATE TABLE cases(case_id INTEGER PRIMARY KEY, month TEXT, team TEXT, amount INTEGER);
            CREATE TABLE case_facts(case_id INTEGER, part TEXT, value INTEGER);
            INSERT INTO cases VALUES (1,'2026-05','甲',5),(2,'2026-05','乙',15),
                                     (3,'2026-06','甲',5),(4,'2026-06','乙',15);
            INSERT INTO case_facts VALUES (1,'a',3),(1,'b',2),(2,'a',9),(2,'b',6),
                                          (3,'a',3),(3,'b',2),(4,'a',9),(4,'b',6);
        """), measurements={"amount": dict(label="金额", table="cases", entity="case_id",
                                          column="amount", unit="元", terms=("金额",),
                                          audit=dict(table="case_facts", entity="case_id", column="value"))})
        sql = "SELECT c.month AS period, c.case_id AS entity, c.amount>10 AS hit, c.team AS a FROM cases c"
        spec = Sample(metric="高额案件占比", direction="up", periods=["2026-05", "2026-06"],
                      axes=["团队"], axis_columns=["team"], hit_definition="金额超过10元",
                      population="all", sql=sql)
        result = await experiment_tools(catalog)[0].handler(spec, EvidenceContext("金额超过10元", ()))
        self.assertTrue(result.data["measurement_check"]["independent"])
        # 明细表复算结果与查询一致时通过；把明细改掉以后逐单复算应报错。
        self.assertEqual([row[2] for row in result.data["rows"]], [1, 1])

    async def test_detail_audit_catches_mismatched_hits(self):
        # 明细复算与查询写入的 hit 不一致时必须报错，而不是只看汇总数字。
        catalog = replace(build(self.folder, "auditdb2", """
            CREATE TABLE cases(case_id INTEGER PRIMARY KEY, month TEXT, team TEXT, amount INTEGER);
            CREATE TABLE case_facts(case_id INTEGER, part TEXT, value INTEGER);
            INSERT INTO cases VALUES (1,'2026-05','甲',5),(2,'2026-05','乙',15),
                                     (3,'2026-06','甲',5),(4,'2026-06','乙',15);
            INSERT INTO case_facts VALUES (1,'a',3),(1,'b',2),(2,'a',9),(2,'b',6),
                                          (3,'a',3),(3,'b',2),(4,'a',9),(4,'b',6);
        """), measurements={"amount": dict(label="金额", table="cases", entity="case_id",
                                          column="amount", unit="元", terms=("金额",),
                                          audit=dict(table="case_facts", entity="case_id", column="value"))})
        # 明细表里 case 4 合计 6 元（4+2），但登记汇总表写成 15 元；查询按 15 判命中，明细复算应为未命中。
        with closing(sqlite3.connect(catalog.path)) as db, db:
            db.execute("UPDATE case_facts SET value=4 WHERE case_id=4 AND part='a'")
            db.execute("UPDATE case_facts SET value=2 WHERE case_id=4 AND part='b'")
        sql = "SELECT c.month AS period, c.case_id AS entity, c.amount>10 AS hit, c.team AS a FROM cases c"
        spec = Sample(metric="高额案件占比", direction="up", periods=["2026-05", "2026-06"],
                      axes=["团队"], axis_columns=["team"], hit_definition="金额超过10元",
                      population="all", sql=sql)
        with self.assertRaisesRegex(ToolError, "逐对象"):
            await experiment_tools(catalog)[0].handler(spec, EvidenceContext("金额超过10元", ()))

    async def test_compiler_generates_sample_sql_when_model_omits_it(self):
        # P7：sql 留空时由程序按登记的分母、命中规则与维度列编译样本查询。
        folder = self.folder / "compiler"
        folder.mkdir()
        db = replace(build(folder, "support", SCHEMAS["support"]),
                     measurements=MEASUREMENTS["support"])
        task = {**TASK, "sql": ""}
        spec = Sample(**task)
        result = await experiment_tools(db)[0].handler(spec, EvidenceContext(QUESTION, ()))
        self.assertEqual([row[1:3] for row in result.data["rows"]], [[4, 1], [4, 3]])
        self.assertEqual(result.data["measurement_check"]["unit"], "秒")
        # 编译结果参与 sample_key，并且同一口径重复编译得到相同 key。
        again = await experiment_tools(db)[0].handler(Sample(**task), EvidenceContext(QUESTION, ()))
        self.assertEqual(result.data["sample_key"], again.data["sample_key"])

    async def test_compiler_refuses_domain_without_registered_rule(self):
        folder = self.folder / "compiler-opaque"
        folder.mkdir()
        db = replace(build(folder, "opaque", SCHEMAS["opaque"]),
                     measurements=MEASUREMENTS["opaque"])
        task = {**TASK, "sql": ""}
        with self.assertRaises(NeedsInput):
            await experiment_tools(db)[0].handler(Sample(**task), EvidenceContext(QUESTION, ()))

    async def test_compiled_sample_keeps_buyer_state_filter(self):
        # 编译路径必须带上 buyer_state 收窄后的分母条件，否则会统计到其他州。
        from pathlib import Path as _Path
        from tests.test_olist import fixture
        with TemporaryDirectory() as directory:
            orders = ("order_id,customer_id,order_status,order_purchase_timestamp,"
                      "order_delivered_customer_date,order_estimated_delivery_date\n"
                      "o1,c1,delivered,2018-01-08,,\no2,c2,delivered,2018-01-09,,\n"
                      "o3,c1,delivered,2018-02-08,,\no4,c2,delivered,2018-02-09,,\n")
            items = ("order_id,order_item_id,product_id,seller_id,price,freight_value\n"
                     "o1,1,p1,s1,1.00,0.10\no2,1,p1,s1,9.00,0.10\n"
                     "o3,1,p1,s1,1.00,0.10\no4,1,p1,s1,9.00,0.10\n")
            catalog = fixture(_Path(directory) / "data.db", orders=orders, order_items=items,
                              customers="customer_id,customer_unique_id,customer_state\n"
                                        "c1,u1,SP\nc2,u2,RJ")
            spec = Sample(metric="高价订单占比", direction="up", periods=["2018-01", "2018-02"],
                          population="delivered", axes=["买家州"], axis_columns=["customer_state"],
                          hit_definition="商品额严格超过5雷亚尔", buyer_state="SP", sql="")
            question = "2018年2月比1月，只看SP州，商品额严格超过5雷亚尔的订单占比上升了吗？按买家州分组"
            result = await experiment_tools(catalog)[0].handler(spec, EvidenceContext(question, ()))
            # 只看 SP：两期各 1 单，命中数 0。若漏掉州筛选会多出 RJ 的 1 单。
            self.assertEqual([row[1:3] for row in result.data["rows"]], [[1, 0], [1, 0]])

    async def test_compiler_handles_count_rule_and_null_measure_values(self):
        # A1/A2：CountRule 编译不再 AttributeError；缺失明细的实体用 COALESCE 成 0，
        # 不产生 NULL hit（真实 Olist 有 775 单 goods_cents 为 NULL）。
        from fractions import Fraction
        from decimal import Decimal
        from app.olist.experiments import compile_sample
        from app.olist.measurement import MeasurementRule
        from app.olist.order_hit import CountRule

        folder = self.folder / "compiler-count"
        folder.mkdir()
        catalog = replace(build(folder, "support", SCHEMAS["support"]),
                          measurements=MEASUREMENTS["support"])
        spec = Sample(metric="多件订单占比", direction="down", periods=["2026-05", "2026-06"],
                      population="all", axes=["团队"], axis_columns=["team"],
                      hit_definition="商品件数大于1件", sql="")
        sql = compile_sample(spec, catalog, "商品件数大于1件", CountRule("items", "件", ">", Decimal(1)))
        self.assertIn('COALESCE(order_totals."items",0)', sql)
        rule = MeasurementRule("首次响应时长", "ticket", "id", "response_seconds", "秒", ">",
                               Fraction(120))
        sql2 = compile_sample(spec, catalog, "首次响应时长严格超过2分钟", rule)
        self.assertIn('COALESCE(ticket."response_seconds",0)', sql2)

    async def test_model_may_omit_sql_in_default_registry(self):
        # A1：默认注册表 semantic_review=True 时，模型端 SampleQuery 允许不写 sql，
        # 由程序按已登记口径编译（此前 SampleQuery.sql 必填，编译路径在默认入口走不到）。
        from tests.test_olist import APPROVED, SAMPLE, fixture
        from app.olist.adaptive import adaptive_prompt, adaptive_registry
        from app.runtime.agent import Agent
        from tests.test_semantic import request
        from unittest.mock import AsyncMock
        import json

        folder = self.folder / "omit-sql"
        folder.mkdir()
        orders = SAMPLE["orders"] + "\nc,x,delivered,2018-08-15,,\nd,x,delivered,2018-08-16,,"
        items = (SAMPLE["order_items"] + "\nc,1,p,s,1.01,0.10\nd,1,p,s,1.01,0.10\nd,2,p,s,1.01,0.10")
        catalog = fixture(folder / "data.db", orders=orders, order_items=items)
        task = dict(metric="多件订单占比", direction="down", periods=["2018-07", "2018-08"],
                    population="delivered_items", axes=["订单状态"], axis_columns=["order_status"],
                    hit_definition="商品件数大于1件")
        question = ("2018年8月比7月，已签收且有商品明细的订单中，多件订单占比下降了吗？"
                    "商品件数大于1件。按订单状态分组")
        model = AsyncMock()
        model.chat.side_effect = [
            {"content": json.dumps({"decision": "approve", "task": task}, ensure_ascii=False)},
            request("compare_rate"),           # 模型不写 sql
            {"content": "完成"}, APPROVED,
        ]
        agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog))
        result = await agent.run(question)
        self.assertEqual(result.status, "completed", result.answer)
        self.assertEqual([row[:3] for row in result.evidence[0]["data"]["rows"]],
                         [["2018-07", 1, 1], ["2018-08", 2, 1]])

    async def test_compiled_sql_passes_verify_and_evidence_carries_sql(self):
        # 2b：编译路径端到端——证据里的 arguments.sql 必须就是编译后的 SQL，
        # 并且 verify 能通过（不是只在 handler 里静默补了 sql）。
        from tests.test_olist import APPROVED, SAMPLE, fixture
        from app.olist.adaptive import adaptive_prompt, adaptive_registry, verify
        from app.runtime.agent import Agent
        from tests.test_semantic import request
        from unittest.mock import AsyncMock
        import json

        folder = self.folder / "compiled-verify"
        folder.mkdir()
        orders = SAMPLE["orders"] + "\nc,x,delivered,2018-08-15,,\nd,x,delivered,2018-08-16,,"
        items = (SAMPLE["order_items"] + "\nc,1,p,s,1.01,0.10\nd,1,p,s,1.01,0.10\nd,2,p,s,1.01,0.10")
        catalog = fixture(folder / "data.db", orders=orders, order_items=items)
        task = dict(metric="多件订单占比", direction="down", periods=["2018-07", "2018-08"],
                    population="delivered_items", axes=["订单状态"], axis_columns=["order_status"],
                    hit_definition="商品件数大于1件")
        question = ("2018年8月比7月，已签收且有商品明细的订单中，多件订单占比下降了吗？"
                    "商品件数大于1件。按订单状态分组")
        model = AsyncMock()
        model.chat.side_effect = [
            {"content": json.dumps({"decision": "approve", "task": task}, ensure_ascii=False)},
            request("compare_rate"),
            {"content": "完成"}, APPROVED,
        ]
        agent = Agent(model, adaptive_registry(catalog), adaptive_prompt(catalog))
        result = await agent.run(question)
        self.assertEqual(result.status, "completed", result.answer)
        sample = result.evidence[0]
        # 编译出的样本 SQL 留在证据里供审计（arguments.sql 是模型给的，仍为空）。
        self.assertIn("SELECT", sample["data"]["sample_sql"])
        self.assertIn("COALESCE(", sample["data"]["sample_sql"])
        self.assertEqual(sample["arguments"]["sql"], "")
        # verify 对「模型没写 sql、程序已编译」的证据链仍应通过
        review = verify({"question": question, "inputs": {"compare_rate": sample["arguments"]}},
                        result.evidence, set())
        self.assertTrue(review.answer, review.feedback)

