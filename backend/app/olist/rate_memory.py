"""只持久化已核验的任务和分支条件，不把旧查询或旧数字作为新证据。"""

import re

from app.tools.base import NeedsInput

from .periods import earlier, explicit_months, follow_periods, resolve_pending
from .population import ORDER_POPULATIONS, Population


STATE = re.compile(r"(?:只看|仅看|仅限|限定|买家州为|买家州是)(?:买家州为?|地区)?([A-Za-z]{2})(?![A-Za-z])州?")
RESET = re.compile(r"取消(?:地区|买家州|州)筛选|恢复全站|所有州")


def remember(scope: dict, evidence: list[dict]) -> dict:
    pos = max(i for i, e in enumerate(evidence) if e["name"] == "compare_rate")
    data = evidence[pos]["data"]
    task = {k: v for k, v in scope["inputs"]["compare_rate"].items() if k != "carry"}
    tests = [{"axis": e["arguments"]["axis"], "hypothesis": e["arguments"]["hypothesis"],
              "sufficient": e["data"]["sufficient"]} for e in evidence[pos+1:] if e["name"] == "test_factor"]
    # Level 3 事后追加的维度也算已检验的假设，追问时不能重复检验同一列。
    tests.extend({"column": e["arguments"]["column"], "sufficient": e["data"].get("sufficient", False)}
                 for e in evidence[pos+1:] if e["name"] == "test_dimension")
    return {"rate_task": task, "comparison": data["comparison"], "factor_path": data["factor_path"],
            **({"measurement_check": data["measurement_check"]} if data.get("measurement_check") else {}),
            "probe_required": data["probe_required"],
            "findings": {"confirmed": data["confirmed"], "tests": tests,
                         "window_sensitive": data.get("window_check", {}).get("blocked", False)}}


def follow_rate(question: str, previous: dict, *, populations: dict[str, Population]) -> dict | None:
    if "rate_task" not in previous:
        return None
    text = "".join(question.split()).strip("，,。？！?!")
    text = re.sub(r"^(?:请|那|继续|按|沿用|用|照)*(?:刚才|上次|之前|原来|相同|同样|同)(?:的)?口径[，,]?", "", text)
    task = dict(previous["rate_task"])
    comparison = dict(previous["comparison"])
    probe = previous["probe_required"]
    temporal = []
    changes = {}
    pending_state = previous.get("pending_buyer_state", False)
    # 先完整识别各项修改。包含无法识别的要求时整句交回规划，不返回已识别的一部分。
    for clause in re.split(r"[，,。；;、]+", text):
        clause = clause.removesuffix("呢")
        change = None
        match = STATE.fullmatch(clause)
        code = re.fullmatch(r"([A-Za-z]{2})(?:州)?", clause) if pending_state else None
        if match or code:
            match = match or code
            change = "buyer_state", match[1].upper()
            pending_state = False
        elif RESET.fullmatch(clause):
            change = "buyer_state", None
            pending_state = False
        elif re.fullmatch(r"(?:只看|仅看|仅限)(?:已签收|已送达)(?:的)?(?:订单)?", clause):
            current = task["population"]
            if (current not in ORDER_POPULATIONS or populations.get(current) != ORDER_POPULATIONS[current]
                    or populations.get("delivered") != ORDER_POPULATIONS["delivered"]):
                return None
            # 已含签收限制的分母继续保留其他条件，仅对全部订单追加签收要求。
            change = "population", "delivered" if current == "all" else current
        elif re.fullmatch(r"(?:只看|仅看|仅限)买家州(?:为|是)?.{0,12}", clause):
            pending_state = True
        elif direction := re.fullmatch(r"(?:改查|改成|改为|换成|看)(上升|下降)", clause):
            change = "direction", "up" if direction[1] == "上升" else "down"
        elif clause in {"不用复查", "不要复查", "不剔除重点组", "去掉重点组复查", "剔除重点组复查"}:
            change = "probe", not clause.startswith("不")
        elif (explicit_months(clause) or re.search("同比|环比|上个?月", clause)
              or clause in {"反过来", "反过来比较", "交换两个月"}):
            temporal.append(clause)
        elif clause not in {"", "再算一次", "再查一次", "重新计算", "重新调查", "再查", "再算"}:
            return None
        if change:
            key, value = change
            if key in changes and changes[key] != value:
                return None
            changes[key] = value
    probe = changes.pop("probe", probe)
    if not probe:
        # 取消复查时目标维度也不再有意义，清掉避免误读。
        task["probe_target"] = None
    task.update(changes)

    # 分散的比较语句整体解析，避免把多个调查当作目标月的依次覆盖。
    if len(temporal) > 1 and sum(len(explicit_months(c)) for c in temporal) > 1:
        temporal = ["".join(temporal)]
    pending = previous.get("pending_rate")
    clarification = None
    for clause in temporal:
        if clause in {"反过来", "反过来比较", "交换两个月"}:
            if pending:
                return None
            comparison = {**comparison, "target": comparison["baseline"],
                          "baseline": comparison["target"], "lag": None}
            continue
        try:
            resolved = (resolve_pending(clause, comparison, pending) if pending else
                        follow_periods(clause, explicit_months(clause), comparison))
        except NeedsInput as exc:
            if exc.resume_scope and "pending_goal" in exc.resume_scope:
                pending = exc.resume_scope["pending_goal"]
                clarification = str(exc)
                continue
            raise
        if not resolved:
            return None
        comparison, pending, clarification = resolved, None, None
    base, target, lag = comparison["baseline"], comparison["target"], comparison["lag"]
    if len(base) == 2:
        base = earlier(target, (int(target[-2:]) - int(base)) % 12 or 12)
    task["periods"] = [base, target]
    if pending or pending_state:
        # 等待字段澄清时保留本轮其他条件，已确认的字段不再重复追问。
        saved = {**previous, "rate_task": task, "comparison": comparison, "probe_required": probe}
        for key, value in (("pending_rate", pending), ("pending_buyer_state", pending_state)):
            if value:
                saved[key] = value
            else:
                saved.pop(key, None)
        questions = []
        if pending:
            questions.append(clarification or f"请为 {pending['target']} 提供同比、环比或基准年月。")
        if pending_state:
            questions.append("请提供两字母买家州代码，例如 SP，也可取消地区筛选。")
        raise NeedsInput(" ".join(questions), resume_scope=saved)
    # 仅从上一轮已通过核验的结构化状态继承。当前轮的 SQL 和证据从头计算。
    task["carry"] = {"lag": lag, "path": previous["factor_path"], "probe": probe}
    task["probe_request"] = ""
    return task


def scope_only(question: str, previous: dict, *, populations: dict[str, Population]) -> bool:
    try:
        return follow_rate(question, previous, populations=populations) is not None
    except NeedsInput:
        return True
