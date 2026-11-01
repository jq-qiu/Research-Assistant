"""按查询内容绑定本轮证据，调度和交付前使用同一份依赖关系。"""


class QueryPlan:
    def __init__(self, labels: dict[str, str], evidence: list[dict]):
        self.labels = labels
        self.evidence = evidence
        self.steps = []

    def add(self, key: str, sql: str, reason: str, depends: list[str]) -> list | None:
        ids = [i for i, e in enumerate(self.evidence, 1) if e["data"]["sql"] == sql]
        label = self.labels[key]
        self.steps.append({"id": key, "label": label, "tool": "execute_sql",
                           "arguments": {"purpose": label, "sql": sql}, "reason": reason,
                           "depends_on": depends, "status": "completed" if ids else "ready", "evidence_ids": ids})
        return self.evidence[ids[0]-1]["data"]["rows"] if ids else None

    def finish(self) -> list[dict]:
        ready = all(s["status"] == "completed" for s in self.steps)
        return [*self.steps, {"id": "report", "label": "核对各维度合计并交付", "tool": None,
                             "depends_on": [s["id"] for s in self.steps], "evidence_ids": [],
                             "status": "ready" if ready else "blocked"}]
