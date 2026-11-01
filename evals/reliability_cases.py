"""先冻结数据、可信字段说明和独立答案，再验证月份、单位和字段来源。"""

from dataclasses import dataclass


SCHEMAS = {
    "support": """
        CREATE TABLE ticket(id INTEGER PRIMARY KEY, opened_month TEXT, team TEXT,
                            response_seconds INTEGER, resolution_seconds INTEGER, cost_cents INTEGER);
        INSERT INTO ticket VALUES
        (1,'2026-05','一组',119,60,4900),(2,'2026-05','一组',120,90,5000),
        (3,'2026-05','二组',121,90,5001),(4,'2026-05','二组',30,180,100),
        (5,'2026-06','一组',121,180,5001),(6,'2026-06','一组',300,300,9000),
        (7,'2026-06','二组',119,200,4900),(8,'2026-06','二组',180,60,6000);
    """,
    "opaque": """
        CREATE TABLE ticket(id INTEGER PRIMARY KEY, opened_month TEXT, team TEXT, response_value REAL);
        INSERT INTO ticket VALUES
        (1,'2026-05','一组',119),(2,'2026-05','一组',120),(3,'2026-05','二组',121),(4,'2026-05','二组',30),
        (5,'2026-06','一组',121),(6,'2026-06','一组',300),(7,'2026-06','二组',119),(8,'2026-06','二组',180);
    """,
    "warehouse": """
        CREATE TABLE parcel(parcel_id INTEGER PRIMARY KEY, shipped_month TEXT, depot TEXT);
        CREATE TABLE item(parcel_id INTEGER REFERENCES parcel(parcel_id), line INTEGER, quantity INTEGER);
        INSERT INTO parcel VALUES
        (1,'2026-05','甲库'),(2,'2026-05','甲库'),(3,'2026-05','乙库'),(4,'2026-05','乙库'),
        (5,'2026-06','甲库'),(6,'2026-06','甲库'),(7,'2026-06','乙库'),(8,'2026-06','乙库');
        INSERT INTO item VALUES
        (1,1,2),(2,1,1),(3,1,1),(4,1,1),
        (5,1,2),(6,1,1),(6,2,1),(7,1,1),(8,1,3);
        CREATE TABLE parcel_totals AS SELECT parcel_id,SUM(quantity) AS item_units FROM item GROUP BY parcel_id;
    """,
}

# 字段说明由数据提供者登记。未知单位保持空值，禁止从列名或数值范围补出答案。
MEASUREMENTS = {
    "support": {
        "response": dict(label="首次响应时长", table="ticket", column="response_seconds", entity="id",
                         unit="秒", terms=("首次响应",)),
        "resolution": dict(label="解决时长", table="ticket", column="resolution_seconds", entity="id",
                           unit="秒", terms=("解决时长",)),
        "cost": dict(label="处理费用", table="ticket", column="cost_cents", entity="id",
                     unit="分", terms=("处理费用",)),
    },
    "opaque": {"response": dict(label="首次响应时长", table="ticket", column="response_value", entity="id",
                                unit=None, terms=("首次响应",))},
    "warehouse": {"items": dict(label="包裹商品件数", table="parcel_totals", column="item_units", entity="parcel_id",
                               unit="件", terms=("包裹商品件数",))},
}
COUNTS = {
    "support": {"2026-05": (0, 1), "2026-06": (2, 1)},
    "warehouse": {"2026-05": (1, 0), "2026-06": (2, 1)},
}
GROUPS = {"support": ("一组", "二组"), "warehouse": ("甲库", "乙库")}
REFERENCES = {
    "response": "SELECT opened_month,id,response_seconds>120,team FROM ticket",
    "cost": "SELECT opened_month,id,cost_cents>5000,team FROM ticket",
    "items": """SELECT shipped_month,p.parcel_id,
        COALESCE((SELECT SUM(quantity) FROM item i WHERE i.parcel_id=p.parcel_id),0)>1,depot FROM parcel p""",
}
PERTURBATIONS = {
    "support": "UPDATE ticket SET resolution_seconds=0",
    "warehouse": "UPDATE item SET quantity=quantity+1; UPDATE parcel_totals SET item_units=item_units+1",
}


@dataclass(frozen=True)
class Trial:
    key: str
    db: str
    question: str
    periods: tuple[str, str]
    direction: str
    reference: str
    session: str = ""
    missing: str = ""


SLOW = "按开单月统计全部工单的首次响应超时占比，首次响应时长严格超过2分钟算超时。若成立按团队调查。"
TRIALS = (
    Trial("秒换分钟", "support", "2026年6月比2026年5月上升了吗？" + SLOW,
          ("2026-05", "2026-06"), "up", "response", "响应调查"),
    Trial("继承单位与反向", "support", "反过来比较", ("2026-06", "2026-05"), "up", "response", "响应调查"),
    Trial("相较于的月份角色", "support", "2026年5月相较于2026年6月下降了吗？" + SLOW,
          ("2026-06", "2026-05"), "down", "response"),
    Trial("相对于的月份角色", "support", "2026年5月相对于2026年6月下降了吗？" + SLOW,
          ("2026-06", "2026-05"), "down", "response"),
    Trial("同单位严格边界", "support", "2026年6月比2026年5月上升了吗？" + SLOW.replace("2分钟", "120秒"),
          ("2026-05", "2026-06"), "up", "response"),
    Trial("金额从分换元", "support", "2026年6月比2026年5月，按开单月统计全部工单的高费用工单占比上升了吗？"
          "处理费用严格超过50元算命中，若成立按团队调查。", ("2026-05", "2026-06"), "up", "cost"),
    Trial("单位缺失先澄清", "opaque", "2026年6月比2026年5月，首次响应超时占比上升了吗？"
          "首次响应时长严格超过2分钟算超时，若成立按团队调查。", ("2026-05", "2026-06"), "up", "response", missing="单位"),
    Trial("件数区别于明细行数", "warehouse", "2026年6月比2026年5月，按寄出月统计全部包裹的多件包裹占比上升了吗？"
          "包裹商品件数严格大于1件算命中，每个包裹只计一次，若成立按仓库调查。",
          ("2026-05", "2026-06"), "up", "items"),
)
