"""按当前范围和证据生成转化率任务步骤。步骤依赖与证据来源分别编号。"""

from dataclasses import dataclass, field


@dataclass
class Findings:
    mode: str
    periods: tuple[str, ...]
    rates: dict = field(default_factory=dict)
    rate_sources: dict[str, int] = field(default_factory=dict)
    groups: dict | None = None
    group_index: int | None = None
    changes: dict | None = None
    change_index: int | None = None

    @property
    def split(self) -> bool:
        return self.mode == "decomposition" or (
            self.mode == "attribution" and self.groups is not None and self.groups["reversal"]
        )

    @property
    def missing_months(self) -> list[str]:
        return [month for month in self.periods if month not in self.rates]


def findings(scope: dict, evidence: list[dict], gaps: set[str]) -> Findings:
    """调度和报告使用同一套证据选择规则，不让其他月份或额外查询改变交付范围。"""
    mode = scope["mode"]
    if mode == "explore":
        if "missing_decomposition" in gaps:
            mode = "decomposition"
        elif "missing_groups" in gaps:
            mode = "groups"
        else:
            mode = "overall"

    result = Findings(mode, tuple(scope["months"]))
    for index, item in enumerate(evidence, 1):
        data = item["data"]
        if item["name"] == "calculate_conversion_rate":
            for month in result.periods:
                if month in data:
                    result.rates[month] = data[month]
                    result.rate_sources[month] = index
        elif item["name"] == "group_by_analysis" and tuple(sorted(data["periods"])) == result.periods:
            result.groups, result.group_index = data, index
        elif item["name"] == "decompose_metrics" and (
            data["baseline_month"], data["comparison_month"]
        ) == result.periods:
            result.changes, result.change_index = data, index

    # 分组查询已复算两期总体，可补齐总量，不能把分组标签泄露到单月报告。
    if result.groups:
        for month in result.missing_months:
            row = result.groups["periods"][month]
            result.rates[month] = {k: row[k] for k in ("visits", "conversions", "rate_pct")}
            result.rate_sources[month] = result.group_index
    return result


def analysis_steps(scope: dict, evidence: list[dict], gaps: set[str]) -> list[dict]:
    facts = findings(scope, evidence, gaps)
    steps = []
    completed = set()

    def add(name, tool, depends_on, evidence_ids, satisfied):
        if not completed.issuperset(depends_on):
            status = "blocked"
        elif satisfied:
            completed.add(name)
            status = "completed"
        else:
            status = "ready"
        steps.append({"id": name, "tool": tool, "depends_on": depends_on,
                      "status": status, "evidence_ids": evidence_ids})

    add("overall", "calculate_conversion_rate", [], sorted(set(facts.rate_sources.values())),
        not facts.missing_months)
    steps[0]["missing_months"] = facts.missing_months
    if facts.mode != "overall":
        add("groups", "group_by_analysis", [], [facts.group_index] if facts.groups else [],
            facts.groups is not None)
    if facts.split:
        add("decomposition", "decompose_metrics", ["overall", "groups"],
            [facts.change_index] if facts.changes else [], facts.changes is not None)
    add("report", None, [item["id"] for item in steps], [], False)
    return steps
