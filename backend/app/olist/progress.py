"""任务定义与完成进度：把「用户要求什么」和「当前证据满足了什么」分开计算。

TaskSpec 是绑定后的任务视图（来自 scope）；TaskProgress 只根据有效证据实时计算，
不保存可变布尔状态。提交与核验读同一份判断。
"""

from dataclasses import dataclass, field, replace

from app.tools.base import ToolError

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

    @classmethod
    def from_goal(cls, scope: dict) -> "TaskSpec":
        """月度调查（investigation.Goal）的同一视图：两套任务模型共享 TaskSpec。

        月度调查没有两期 periods / factor_path 概念：baseline/target 取 scope 的月份，
        axes 取 focus，stop_when 由 major 推导；probe 保留。
        """
        focus = tuple(scope.get("focus") or ())
        major = bool(scope.get("major"))
        return cls(
            metric=str(scope.get("mode", "")),
            population=str(scope.get("population", "") or ""),
            direction=str(scope.get("direction", "") or ""),
            baseline=str(scope.get("baseline", "") or ""),
            target=str(scope.get("target", "") or ""),
            axes=focus,
            probe_required=bool(scope.get("probe")),
            probe_target=None,
            stop_when="major_either" if major else "model",
            order="free",
            stop="major_either" if major else "model",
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



@dataclass
class Walk:
    """一次证据遍历的结果。verify 与 evaluate 共用同一份判定。"""

    groups: dict = field(default_factory=dict)   # 证据编号 -> (axis, driver)
    probes: set = field(default_factory=set)     # 父 test 证据编号
    extra: list = field(default_factory=list)    # test_dimension 证据编号（事后追加维度）
    reached: bool = False
    error: str = ""                              # 取证违规，应反馈给模型改正


def walk(evidence: list[dict], start: int, chain: set[int], path: FactorPath, rows: list,
         *, confirmed: bool, probe_target: str | None = None, strict: bool = True,
         verify_numbers: bool = True, path_axes: tuple = ()) -> Walk:
    """按证据顺序重放 test_factor / probe_driver。

    strict=True（verify）遇到第一条违规就停并记录 error；
    strict=False（evaluate）跳过不合规的条目继续算，只用于容错估计进度。
    """
    from .experiments import reconcile

    result = Walk()
    for index, item in enumerate(evidence[start:], start + 1):
        if item["name"] == "compare_rate":
            continue
        params, fact = item["arguments"], item["data"]
        if not confirmed:
            if strict:
                result.error = "变化前提不成立，不能继续归因。"
                return result
            continue
        if item["name"] == "test_factor":
            axis = params["axis"]
            tested = {g[0] for g in result.groups.values()}
            if params.get("sample_id") not in chain or axis in tested:
                if strict:
                    result.error = "分组重复或与汇总不是同一批样本。"
                    return result
                continue
            blocked = path.blocked(axis, tested, result.reached)
            if blocked:
                if strict:
                    result.error = blocked
                    return result
                continue
            try:
                mix, within, driver = consistent(rows, fact["rows"])
            except ToolError as exc:
                if strict:
                    result.error = str(exc)
                    return result
                continue
            result.reached = result.reached or sufficient(
                path.criterion(params["hypothesis"]), rows, mix, within)
            result.groups[index] = (axis, driver)
        elif item["name"] == "test_dimension":
            column = str(params.get("column", "")).lower()
            tested = {g[0] for g in result.groups.values()}
            # 已声明维度按位置映射到 a/b；未提供时只要求至少检验过一组。
            declared = set("ab"[:len(path_axes)]) if path_axes else tested
            if not column or params.get("sample_id") not in chain or any(
                    e["arguments"].get("column", "").lower() == column for e in evidence[start:index - 1]
                    if e["name"] == "test_dimension"):
                if strict:
                    result.error = "追加维度重复或与汇总不是同一批样本。"
                    return result
                continue
            # 事后追加维度只属于开放式调查：用户指定的顺序/停止条件优先，且两个声明维度先查完。
            if path.order != "free" or path.stop != "model" or not tested or not declared <= tested:
                if strict:
                    result.error = "追加维度只用于未限定顺序和停止条件、且已查完声明维度的调查。"
                    return result
                continue
            try:
                mix, within, driver = consistent(rows, fact["rows"])
            except ToolError as exc:
                if strict:
                    result.error = str(exc)
                    return result
                continue
            result.reached = result.reached or sufficient(
                path.criterion("mix"), rows, mix, within)
            result.extra.append(index)
        elif item["name"] == "probe_driver":
            parent = params["test_id"]
            if parent not in result.groups or parent in result.probes:
                if strict:
                    result.error = "复查缺少对应分组或重复执行。"
                    return result
                continue
            if probe_target and result.groups[parent][0] != probe_target:
                if strict:
                    result.error = "复查的不是用户指定的分组，请对正确分组调用 probe_driver。"
                    return result
                # 非严格模式仍记录该复查，供 evaluate 报 wrong_probe_target。
                result.probes.add(parent)
                continue
            if verify_numbers:
                try:
                    reconcile(result.groups[parent][1], rows, fact["rows"])
                except ToolError as exc:
                    if strict:
                        result.error = str(exc)
                        return result
                    continue
            result.probes.add(parent)
        else:
            if strict:
                result.error = "存在无法核实的证据。"
                return result
    return result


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
    # 与 verify 共用同一份证据遍历（progress.walk）：同一口径链上的编号都算同一批样本。
    chain = chain_from_evidence or {start}
    state = walk(evidence, start, chain, path, rows, confirmed=True,
                 probe_target=probe_target, strict=False, verify_numbers=False,
                 path_axes=task.axes or (sample["arguments"].get("axes") or ()))
    groups = {i: axis for i, (axis, _) in state.groups.items()}
    probes = state.probes
    reached = state.reached
    for index, item in enumerate(evidence[start:], start + 1):
        if index in groups:
            axis = groups[index]
            progress.completed.append(f"test_factor:{item['arguments']['hypothesis']}:{axis}")
    for parent in sorted(probes):
        progress.completed.append(f"probe_driver:{groups[parent]}")
        if probe_target and groups[parent] != probe_target:
            progress.reason = "wrong_probe_target"
    for index in state.extra:
        column = evidence[index - 1]["arguments"].get("column", "")
        progress.completed.append(f"test_dimension:{column}")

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
