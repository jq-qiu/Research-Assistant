"""任务定义与完成进度：把「用户要求什么」和「当前证据满足了什么」分开计算。

TaskSpec 是绑定后的任务视图（来自 scope）；TaskProgress 只根据有效证据实时计算，
不保存可变布尔状态。提交与核验读同一份判断。
"""

from dataclasses import dataclass, field, replace

from .experiments import consistent, sufficient, totals
from .rate_task import FactorPath


@dataclass(frozen=True)
class TaskSpec:
    metric: str
    population: str
    direction: str
    baseline: str
    target: str
    axes: tuple[str, ...]
    probe_required: bool
    probe_target: str | None
    stop_when: str
    order: str
    stop: str

    @classmethod
    def from_scope(cls, scope: dict, evidence: list[dict] | None = None) -> "TaskSpec":
        locked = scope.get("inputs", {}).get("compare_rate") or {}
        path = scope.get("factor_path") or locked.get("factor_path") or {}
        comparison = scope.get("comparison") or {}
        periods = locked.get("periods") or ["", ""]
        probe = locked.get("carry", {}).get("probe") if locked.get("carry") else locked.get("probe_required")
        axes = tuple(locked.get("axes") or ())
        order = str(path.get("order", "free"))
        stop = str(path.get("stop", "model"))
        data = {}
        sample_args: dict = {}
        if evidence:
            sample = next((e for e in reversed(evidence) if e.get("name") == "compare_rate"), None)
            if sample:
                data = sample.get("data", {})
                sample_args = sample.get("arguments", {})
                args = sample_args
                if not axes:
                    axes = tuple(args.get("axes") or ())
                if not path:
                    path = data.get("factor_path") or {}
                    order = str(path.get("order", "free"))
                    stop = str(path.get("stop", "model"))
                if not probe and "probe_required" in data:
                    probe = data["probe_required"]
                if probe is None and args.get("probe_required") is not None:
                    probe = args["probe_required"]
        return cls(
            metric=str(locked.get("metric", "")),
            population=str(locked.get("population", "")),
            direction=str(locked.get("direction", "")),
            baseline=str(comparison.get("baseline", periods[0])),
            target=str(comparison.get("target", periods[-1])),
            axes=axes,
            probe_required=bool(probe) if probe is not None else False,
            probe_target=(locked.get("probe_target") or data.get("probe_target")
                          or (sample_args.get("probe_target") if evidence else None)),
            stop_when=str(locked.get("stop_when", stop)),
            order=order,
            stop=stop,
        )

    def path(self) -> FactorPath:
        return FactorPath(self.order, self.stop)


@dataclass
class TaskProgress:
    completed: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    allowed_actions: list[str] = field(default_factory=list)
    can_finish: bool = False
    explicit_stop: bool = False
    reached: bool = False
    reason: str = ""

    def to_dict(self) -> dict:
        return {"completed": list(self.completed), "pending": list(self.pending),
                "allowed_actions": list(self.allowed_actions), "can_finish": self.can_finish,
                "reason": self.reason}


def sample_chain(evidence: list[dict]) -> tuple[int | None, set[int]]:
    """当前证据链：(最新 compare_rate 编号, 同 sample_key 的全部 compare_rate 编号)。

    verify 与 evaluate 共用同一份定义，避免两边各自算链而分叉。
    """
    latest = next((i for i in range(len(evidence), 0, -1) if evidence[i - 1]["name"] == "compare_rate"), None)
    if not latest:
        return None, set()
    key = evidence[latest - 1]["data"].get("sample_key")
    if key is None:
        return latest, {latest}
    chain = {i for i in range(1, len(evidence) + 1)
             if evidence[i - 1]["name"] == "compare_rate" and evidence[i - 1]["data"].get("sample_key") == key}
    return min(chain), chain



def evaluate(task: TaskSpec, evidence: list[dict]) -> TaskProgress:
    """纯函数：只读任务定义与有效证据，返回当前完成情况。"""
    progress = TaskProgress()
    start, chain_from_evidence = sample_chain(evidence)
    if not start:
        progress.pending = ["compare_rate"]
        progress.allowed_actions = ["compare_rate"]
        return progress
    sample = evidence[start - 1]
    data = sample["data"]
    # 证据里的 probe_required / probe_target 是执行时核对过的权威值。
    probe_required = bool(data.get("probe_required", task.probe_required))
    probe_target = sample["arguments"].get("probe_target") or task.probe_target
    confirmed = bool(data.get("confirmed"))
    if not task.axes and sample["arguments"].get("axes"):
        task = replace(task, axes=tuple(sample["arguments"]["axes"]))
    if task.order == "free" and data.get("factor_path"):
        task = replace(task, order=str(data["factor_path"].get("order", "free")),
                       stop=str(data["factor_path"].get("stop", task.stop)))
    blocked = bool(data.get("window_check", {}).get("blocked"))
    rows = totals(data)
    progress.completed.append("compare_rate")

    if not confirmed or blocked:
        progress.can_finish = True
        progress.reason = "window_blocked" if blocked else "premise_refuted"
        return progress

    path = task.path()
    # 同一口径链上所有 compare_rate 编号都代表同一批样本（与 verify 共用 sample_chain）。
    chain = chain_from_evidence or {start}
    groups: dict[int, str] = {}
    probes: set[int] = set()
    reached = False
    for index, item in enumerate(evidence[start:], start + 1):
        if item["name"] == "compare_rate":
            continue
        if item["name"] == "test_factor":
            axis = item["arguments"]["axis"]
            tested = set(groups.values())
            if item["arguments"].get("sample_id") not in chain or axis in tested:
                continue
            if path.blocked(axis, tested, reached):
                continue
            mix, within, _ = consistent(rows, item["data"]["rows"])
            reached = reached or sufficient(path.criterion(item["arguments"]["hypothesis"]), rows, mix, within)
            groups[index] = axis
            progress.completed.append(f"test_factor:{item['arguments']['hypothesis']}:{axis}")
        elif item["name"] == "probe_driver":
            parent = item["arguments"]["test_id"]
            if parent not in groups:
                continue
            probes.add(parent)
            progress.completed.append(f"probe_driver:{groups[parent]}")
            if probe_target and groups[parent] != probe_target:
                progress.reason = "wrong_probe_target"

    tested_axes = set(groups.values())
    axes = task.axes or ("a",)

    if progress.reason == "wrong_probe_target":
        return progress
    if probes and not probe_required:
        progress.reason = "unexpected_probe"
        return progress
    if not groups:
        # 还没有检验过任何分组时，先要求分组检验（与 verify 的 missing_test 一致）。
        progress.pending.append("test_factor:a" if axes else "test_factor")
        progress.allowed_actions.append("test_factor:a" if axes else "test_factor")
        progress.reason = "missing_test"
        return progress
    # 顺序约束优先于复查：order=first 且未达标时，用户要求「解释不了再查 b」，
    # 必须先完成另一个维度，不能直接去复查 a（与 verify 的 missing_alternative 一致）。
    needs_second = path.needs_second(reached)
    if needs_second and len(groups) < len(axes):
        missing = [f"test_factor:{'ab'[pos]}" for pos in range(len(axes)) if "ab"[pos] not in tested_axes]
        progress.pending.extend(missing)
        progress.allowed_actions.extend(missing)
        progress.reason = "missing_alternative"
        return progress
    if probe_required and not probes:
        progress.pending.append("probe_driver")
        progress.reason = "missing_probe"
        if probe_target and probe_target not in tested_axes:
            # 指定的复查维度还没被检验过：先允许对该维度 test_factor，否则调度会卡住。
            progress.pending.insert(0, f"test_factor:{probe_target}")
            progress.allowed_actions.append(f"test_factor:{probe_target}")
            return progress
        if probe_target:
            progress.allowed_actions.append(f"probe_driver:{probe_target}")
        else:
            progress.allowed_actions.extend(f"probe_driver:{axis}" for axis in sorted(tested_axes))
        return progress
    # 仍可做的合法动作：顺序允许的未检验维度。
    if task.order != "free" and len(axes) > 1 and "b" not in tested_axes:
        if not path.blocked("b", tested_axes, reached):
            progress.allowed_actions.append("test_factor:b")
    if task.stop == "model" and len(axes) > 1 and task.order == "free":
        progress.allowed_actions.extend(f"test_factor:{'ab'[pos]}" for pos in range(len(axes))
                                        if "ab"[pos] not in tested_axes)

    progress.can_finish = True
    progress.reached = reached
    # 只有明确判据达标或走到顺序末尾时才跳过模型直接送审；stop=model 仍由模型决定。
    ordered_end = path.order != "free" and any(
        item["name"] == "test_factor" and item["arguments"].get("axis") == "b"
        for item in evidence[start:])
    progress.explicit_stop = reached or ordered_end
    return progress
