"""两期调查独立留出批次。先固定题面、原始数据和逐期参考计数，再运行两个版本。"""

from dataclasses import dataclass


SCHEMAS = {
    "cinema": """
        CREATE TABLE admission(ticket INTEGER PRIMARY KEY, visit_month TEXT, hall TEXT,
                               wait_minutes INTEGER, watch_minutes INTEGER);
        INSERT INTO admission VALUES
        (1,'2025-01','东厅',16,90),(2,'2025-01','东厅',15,88),(3,'2025-01','西厅',3,72),(4,'2025-01','西厅',8,92),
        (5,'2025-12','东厅',17,70),(6,'2025-12','东厅',24,93),(7,'2025-12','西厅',15,96),(8,'2025-12','西厅',7,82),
        (9,'2026-01','东厅',16,71),(10,'2026-01','东厅',19,94),(11,'2026-01','西厅',15,70),(12,'2026-01','西厅',25,73),
        (13,'2026-02','东厅',7,73),(14,'2026-02','东厅',10,78),(15,'2026-02','西厅',23,88),(16,'2026-02','西厅',15,80);
    """,
    "dispatch": """
        CREATE TABLE shipment(parcel INTEGER PRIMARY KEY, sent_month TEXT, hub TEXT);
        CREATE TABLE incident(parcel INTEGER REFERENCES shipment(parcel), kind TEXT);
        INSERT INTO shipment VALUES (1,'2024-08','北站'),(2,'2024-08','北站'),(3,'2024-08','南站'),(4,'2024-08','南站'),
        (5,'2024-09','北站'),(6,'2024-09','北站'),(7,'2024-09','南站'),(8,'2024-09','南站');
        INSERT INTO incident VALUES (1,'破损'),(1,'破损'),(3,'延误'),(5,'破损'),(6,'破损'),(6,'延误'),(7,'破损'),(7,'破损');
    """,
}

# 每月两个组各有两张票或两个包裹。答案只传给评分器。
COUNTS = {
    "cinema": {"2025-01": (1, 0), "2025-12": (2, 0), "2026-01": (2, 1), "2026-02": (0, 1)},
    "dispatch": {"2024-08": (1, 0), "2024-09": (2, 1)},
}
GROUPS = {"cinema": ("东厅", "西厅"), "dispatch": ("北站", "南站")}
SLOW = "按入场月统计等候超时票占比，每张票等候严格超过15分钟算超时。若成立按影厅调查。"


@dataclass(frozen=True)
class Trial:
    key: str
    db: str
    question: str
    periods: tuple[str, str]
    direction: str
    session: str = ""
    missing: str = ""


TRIALS = (
    Trial("反向比较", "cinema", "2025年12月比2026年1月下降了吗？" + SLOW, ("2026-01", "2025-12"), "down"),
    Trial("同比", "cinema", "2026年1月同比是否上升？" + SLOW, ("2025-01", "2026-01"), "up"),
    Trial("跨年环比", "cinema", "2026年1月环比上升了吗？" + SLOW, ("2025-12", "2026-01"), "up", "连续"),
    Trial("追问并纠正前提", "cinema", "那2月呢？", ("2026-01", "2026-02"), "up", "连续"),
    Trial("错误前提", "cinema", "从2025年12月到2026年1月下降了吗？" + SLOW, ("2025-12", "2026-01"), "down"),
    Trial("一对多", "dispatch", "2024年9月比8月，按寄出月统计的破损包裹占比是否上升？"
          "每个包裹只计一次，有一条或多条破损记录就命中。若成立按站点调查。", ("2024-08", "2024-09"), "up"),
    Trial("缺字段", "dispatch", "2024年9月比8月按寄出月统计的破损包裹占比上升了吗？"
          "有破损记录就命中，请按司机工龄拆分。", ("2024-08", "2024-09"), "up", missing="工龄"),
)

SCHEMAS_BATCH2 = {
    "clinic": """
        CREATE TABLE visit(visit INTEGER PRIMARY KEY, seen_month TEXT, clinic TEXT,
                           wait_minutes INTEGER);
        INSERT INTO visit VALUES
        (1,'2025-04','一院',10),(2,'2025-04','一院',26),(3,'2025-04','二院',30),(4,'2025-04','二院',12),
        (5,'2025-05','一院',18),(6,'2025-05','一院',29),(7,'2025-05','二院',22),(8,'2025-05','二院',31),
        (9,'2025-06','一院',9),(10,'2025-06','一院',12),(11,'2025-06','二院',27),(12,'2025-06','二院',11);
    """,
    "repair": """
        CREATE TABLE work_order(job INTEGER PRIMARY KEY, opened_month TEXT, crew TEXT, rework INTEGER);
        INSERT INTO work_order VALUES
        (1,'2024-03','甲组',1),(2,'2024-03','甲组',0),(3,'2024-03','乙组',1),(4,'2024-03','乙组',0),
        (5,'2024-04','甲组',1),(6,'2024-04','甲组',1),(7,'2024-04','乙组',1),(8,'2024-04','乙组',0);
    """,
}

# 每月两组各 2 条。clinic 04→05 上升、05→06 下降；repair 03→04 上升。
# 每期按 GROUPS_BATCH2 顺序的逐组命中数（每组 2 条）
COUNTS_BATCH2 = {
    "clinic": {"2025-04": (1, 1), "2025-05": (2, 2), "2025-06": (0, 1)},
    "repair": {"2024-03": (1, 1), "2024-04": (2, 1)},
}
GROUPS_BATCH2 = {"clinic": ("一院", "二院"), "repair": ("甲组", "乙组")}

CLINIC = "按就诊月统计的等候超时比，每张挂号单等候严格超过15分钟算超时。若成立按院区调查。"
REWORK = "按开工月统计的返工工单占比，rework=1 表示返工。若成立按班组调查。"

TRIALS_BATCH2 = (
    Trial("等候超时-上升", "clinic", "2025年5月比4月等候超时比上升了吗？" + CLINIC, ("2025-04", "2025-05"), "up"),
    Trial("等候超时-反向", "clinic", "2025年6月比5月下降了吗？" + CLINIC, ("2025-05", "2025-06"), "down"),
    Trial("返工率-上升", "repair", "2024年4月比3月返工工单占比上升了吗？" + REWORK, ("2024-03", "2024-04"), "up"),
    Trial("返工率-缺字段", "repair", "2024年4月比3月返工工单占比上升了吗？按开工月统计的返工工单占比。"
          "请按工龄拆分。", ("2024-03", "2024-04"), "up", missing="工龄"),
    # 2025-04 → 2025-05 实际是上升（2/4 → 4/4），问下降：前提不成立，应停止归因。
    Trial("等候超时-错误前提", "clinic", "2025年5月比4月等候超时比下降了吗？" + CLINIC,
          ("2025-04", "2025-05"), "down"),
    # 反向比较：4月比5月是下降（2/4 vs 4/4），问下降成立。
    Trial("返工率-反向比较", "repair", "2024年3月比4月返工工单占比下降了吗？" + REWORK,
          ("2024-04", "2024-03"), "down"),
)

BATCH2 = dict(schemas=SCHEMAS_BATCH2, counts=COUNTS_BATCH2, groups=GROUPS_BATCH2, trials=TRIALS_BATCH2)

