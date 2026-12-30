"""指标目录必须同时约束提示词、可执行维度、候选因素与口径来源。"""

import unittest

from app.olist.investigation import Goal, PLAN
from app.olist.semantics import DIMENSIONS, FACTORS, MEASURES, RATIOS
from app.retrieval.business import OLIST
from app.tools.base import NeedsInput


def _catalog_ready() -> bool:
    """Olist 公开数据不入库，未导入时跳过依赖真实目录的用例。"""
    from app.olist.catalog import load_catalog

    try:
        load_catalog()
    except ValueError:
        return False
    return True


class SemanticLayerTests(unittest.TestCase):
    def test_semantic_contract(self):
        self.assertEqual(set(RATIOS), {k for k, s in MEASURES.items() if s.ratio})
        for code, spec in MEASURES.items():
            self.assertIn(code, PLAN)
            self.assertIn(spec.name, PLAN)
            self.assertTrue(set(spec.dimensions) <= DIMENSIONS.keys())
            self.assertTrue(set(spec.factors) <= FACTORS.keys())
            self.assertEqual(OLIST.ground(spec.source, [])[0]["id"], spec.source)
            for factor in spec.factors:
                goal = Goal(mode=code, direction="down", hypotheses=[factor])
                goal.check()
                self.assertTrue(set(goal.focus) <= set(spec.dimensions))

    def test_unknown_metric_or_factor_cannot_become_sql(self):
        for mode, factor in (("unregistered", "volume"), ("late", "fake_mix"), ("decline", "regions_mix")):
            with self.assertRaises(NeedsInput):
                Goal(mode=mode, direction="up", hypotheses=[factor]).check()


class DataDrivenDimensionTests(unittest.TestCase):
    """P4：候选维度从快照实测，不再只写在提示词或业务常量里。"""

    def test_dimensions_are_read_from_the_database(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.olist import dimensions
        from tests.test_olist import fixture

        with TemporaryDirectory() as directory:
            path = Path(directory) / "data.db"
            catalog = fixture(
                path,
                orders="order_id,customer_id,order_status,order_purchase_timestamp,"
                       "order_delivered_customer_date,order_estimated_delivery_date\n"
                       "o1,c1,delivered,2018-01-08,,\no2,c2,canceled,2018-01-09,,\n"
                       "o3,c1,delivered,2018-02-08,,\no4,c2,delivered,2018-02-09,,\n",
                customers="customer_id,customer_unique_id,customer_state\nc1,u1,SP\nc2,u2,RJ")
            found = {c.column: c for c in dimensions.candidates(catalog)}
            # 与分母表同表的低基数字段，以及经共享键可达的字段，都应被发现。
            self.assertIn("order_status", found)
            self.assertIn("customer_state", found)
            self.assertGreaterEqual(found["customer_state"].distinct, 2)
            # 高基数或主键列不能成为分组维度。
            self.assertNotIn("order_id", found)
            self.assertNotIn("customer_id", found)

    def test_dimension_describe_includes_sample_values(self):
        # 候选维度附带少量真实取值，规划器才能把题面用词（「窗口」）对到字段取值（东窗/西窗）。
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.olist import dimensions
        from tests.test_olist import fixture

        with TemporaryDirectory() as directory:
            catalog = fixture(
                Path(directory) / "data.db",
                orders="order_id,customer_id,order_status,order_purchase_timestamp,"
                       "order_delivered_customer_date,order_estimated_delivery_date\n"
                       "o1,c1,delivered,2018-01-08,,\no2,c2,canceled,2018-01-09,,\n"
                       "o3,c1,delivered,2018-02-08,,\no4,c2,delivered,2018-02-09,,\n",
                customers="customer_id,customer_unique_id,customer_state\nc1,u1,SP\nc2,u2,RJ")
            found = {c.column: c for c in dimensions.candidates(catalog)}
            self.assertEqual(set(found["customer_state"].values), {"SP", "RJ"})
            described = {item["column"]: item for item in dimensions.describe(catalog)}
            self.assertEqual(set(described["customer_state"]["values"]), {"SP", "RJ"})

    def test_scan_skips_primary_key_and_high_cardinality(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.olist import dimensions
        from tests.test_olist import fixture

        rows = "\n".join(f"o{i},c{i},{'delivered' if i % 2 else 'canceled'},2018-01-08,,"
                         for i in range(1, 151))
        customers = "\n".join(f"c{i},u{i},S{i:03d}" for i in range(1, 151))
        with TemporaryDirectory() as directory:
            catalog = fixture(
                Path(directory) / "data.db",
                orders="order_id,customer_id,order_status,order_purchase_timestamp,"
                       "order_delivered_customer_date,order_estimated_delivery_date\n" + rows,
                customers="customer_id,customer_unique_id,customer_state\n" + customers)
            found = {c.column for c in dimensions.candidates(catalog)}
            # customer_state 有 150 个取值超过上限；customer_id 是对象身份，都不是可分组维度。
            self.assertNotIn("customer_state", found)
            self.assertNotIn("customer_id", found)
            self.assertIn("order_status", found)


class PlannerDimensionPayloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_planner_payload_lists_dimensions_from_snapshot(self):
        # 规划器直接拿到实测维度清单，不依赖提示词里写死的业务常量。
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.olist.rate_task import rate_planner, RateTask
        from tests.test_olist import fixture

        with TemporaryDirectory() as directory:
            catalog = fixture(
                Path(directory) / "data.db",
                orders="order_id,customer_id,order_status,order_purchase_timestamp,"
                       "order_delivered_customer_date,order_estimated_delivery_date\n"
                       "o1,c1,delivered,2018-01-08,,\no2,c2,canceled,2018-01-09,,\n"
                       "o3,c1,delivered,2018-02-08,,\no4,c2,delivered,2018-02-09,,\n",
                customers="customer_id,customer_unique_id,customer_state\nc1,u1,SP\nc2,u2,RJ")
            task = RateTask.model_validate(dict(
                metric="取消率", direction="up", periods=["2018-01", "2018-02"], population="all",
                axes=["买家州"], axis_columns=["customer_state"], hit_definition="取消率"))
            reply = json.dumps({"decision": "approve", "task": task.model_dump(mode="json")},
                               ensure_ascii=False)
            captured = {}

            async def ask(messages):
                captured.update(json.loads(messages[1]["content"]))
                return reply

            await rate_planner(catalog)("调查取消率上升，按买家州分组", [], {}, ask)
            columns = {item["column"] for item in captured["dimensions"]}
            self.assertIn("customer_state", columns)
            self.assertIn("order_status", columns)

    def test_numeric_measure_columns_are_not_grouping_dimensions(self):
        # 真实模型在第二批 holdout 里把 wait_minutes / rework 当成可分组维度追加，属于误用。
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
        from check_unseen_db import build
        from holdout_cases import SCHEMAS_BATCH2
        from app.olist import dimensions

        with TemporaryDirectory() as directory:
            clinic = build(Path(directory), "clinic", SCHEMAS_BATCH2["clinic"])
            repair = build(Path(directory), "repair", SCHEMAS_BATCH2["repair"])
            self.assertEqual([c.column for c in dimensions.candidates(clinic)], ["clinic"])
            self.assertEqual([c.column for c in dimensions.candidates(repair)], ["crew"])

    def test_dimension_cache_invalidates_when_snapshot_version_changes(self):
        # A3：prepare() 原子替换同一路径后，缓存键必须带 version，否则返回旧 schema 的维度。
        import shutil
        import sys
        from pathlib import Path
        from tempfile import TemporaryDirectory
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
        from app.olist import dimensions
        from app.olist.catalog import Catalog
        from check_unseen_db import build

        ddl1 = """CREATE TABLE t(id INTEGER PRIMARY KEY, month TEXT, kind TEXT, v INTEGER);
        INSERT INTO t VALUES (1,'2025-01','A',1),(2,'2025-01','B',2);"""
        ddl2 = """CREATE TABLE t(id INTEGER PRIMARY KEY, month TEXT, kind TEXT, v INTEGER, extra TEXT);
        INSERT INTO t VALUES (1,'2025-01','A',1,'x'),(2,'2025-01','B',2,'y');"""
        with TemporaryDirectory() as directory:
            first = build(Path(directory), "v1", ddl1)
            self.assertEqual([c.column for c in dimensions.candidates(first)], ["kind"])
            second = build(Path(directory), "v2", ddl2)
            shutil.copy(second.path, first.path)
            replaced = Catalog(first.path, "version-2", first.counts, populations=first.populations)
            self.assertEqual([c.column for c in dimensions.candidates(replaced)], ["extra", "kind"])

    def test_fanout_dimension_gets_aggregate_form(self):
        # B5：一对多路径的维度（如 payment_type）标记 aggregate，可按实体取代表值后再分组。
        from app.olist import dimensions
        from tests.test_olist import SAMPLE, fixture
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            orders = SAMPLE["orders"] + "\nc,c1,delivered,2018-07-05,,"
            pay = (SAMPLE["order_payments"] + "\nc,1,voucher,1,1.00")
            catalog = fixture(Path(directory) / "data.db", orders=orders, order_payments=pay)
            found = {c.column: c for c in dimensions.candidates(catalog)}
            self.assertIn("payment_type", found)
            self.assertTrue(found["payment_type"].aggregate)
            self.assertFalse(found["payment_type"].groupable)
            sql = found["payment_type"].aggregate_sql("orders", "order_id", "o")
            self.assertIn("GROUP BY o.\"order_id\"", sql)
            self.assertIn("MAX(", sql)

    def test_metric_definitions_come_from_declarative_json(self):
        # C3：指标/维度/因子声明在 semantics.json，改 JSON 即生效；结构不合法会被拒绝。
        import json
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from app.olist.semantics import load_semantics

        dims, measures, factors = load_semantics()
        self.assertIn("late", measures)
        self.assertIn("regions", dims)
        self.assertIn("regions_mix", factors)

        with TemporaryDirectory() as directory:
            path = Path(directory) / "semantics.json"
            base = json.loads(Path("app/olist/semantics.json").read_text(encoding="utf-8"))
            path.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
            dims2, measures2, factors2 = load_semantics(path)
            self.assertEqual(set(measures2), set(measures))
            # 引用未声明维度时必须报错
            bad = json.loads(json.dumps(base))
            bad["measures"]["late"]["dimensions"] = ["nosuch"]
            path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_semantics(path)

    def test_ratio_sql_is_declarative_too(self):
        # L4 剩余：五个指标的样本 SQL 也迁到 semantics.json（用占位符拼 BASKET / CUTOFF）。
        import json
        from pathlib import Path
        from app.olist.semantics import RATIOS, repurchase, SEMANTICS_FILE
        data = json.loads(Path(SEMANTICS_FILE).read_text(encoding="utf-8"))
        self.assertIn("ratios", data)
        self.assertIn("basket", data["sql"])
        # 每个 ratio 指标的 samples 都来自 json（检查关键片段）
        self.assertIn("review_score", RATIOS["bad_review"].samples)
        self.assertIn("delivered_customer_date", RATIOS["late"].samples)
        self.assertIn("unixepoch", repurchase(30).samples)
        # 改 json 里的 definition 会改变 Metric（不是写死在 python）
        self.assertIn("首单", repurchase(30).definition)

    @unittest.skipUnless(_catalog_ready(), "需要先运行 python -m app.olist.prepare 导入 Olist 公开数据")
    def test_compile_sample_supports_aggregate_dimensions(self):
        # L7 剩余：fan-out 维度（aggregate）也能走确定性编译路径，不再要求模型手写 SQL。
        from app.olist.catalog import load_catalog
        from app.olist.experiments import Sample, compile_sample
        from app.olist.measurement import measurement_rule

        catalog = load_catalog()
        spec = Sample(metric="每单商品额超过100雷亚尔的订单占比", direction="up",
                      periods=["2018-01", "2018-02"], population="all",
                      axes=["支付类型"], axis_columns=["payment_type"],
                      hit_definition="每单商品额超过100雷亚尔", sql="")
        rule = measurement_rule(catalog, spec, "每单商品额超过100雷亚尔的订单占比")
        sql = compile_sample(spec, catalog, "每单商品额超过100雷亚尔", rule)
        self.assertIn("dim_0.label AS a", sql)
        self.assertIn("MAX(", sql)
        self.assertIn('"payments"."payment_type"', sql)

