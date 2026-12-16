"""只持久化已核验的任务和分支条件，不把旧查询或旧数字作为新证据。"""

import re

from app.tools.base import NeedsInput

from .periods import earlier, explicit_months, follow_periods, resolve_pending


STATE = re.compile(r"(?:只看|仅看|仅限|限定|买家州为|买家州是)(?:买家州为?|地区)?([A-Za-z]{2})(?![A-Za-z])州?")
RESET = re.compile(r"取消(?:地区|买家州|州)筛选|恢复全站|所有州")


def remember(scope: dict, evidence: list[dict]) -> dict:
    pos = max(i for i, e in enumerate(evidence) if e["name"] == "compare_rate")
    data = evidence[pos]["data"]
    task = {k: v for k, v in scope["inputs"]["compare_rate"].items() if k != "carry"}
    tests = [{"axis": e["arguments"]["axis"], "hypothesis": e["arguments"]["hypothesis"],
              "sufficient": e["data"]["sufficient"]} for e in evidence[pos+1:] if e["name"] == "test_factor"]
    return {"rate_task": task, "comparison": data["comparison"], "factor_path": data["factor_path"],
            "probe_required": data["probe_required"],
            "findings": {"confirmed": data["confirmed"], "tests": tests,
                         "window_sensitive": data.get("window_check", {}).get("blocked", False)}}


def follow_rate(question: str, previous: dict) -> dict | None:
    if "rate_task" not in previous:
        return None
    text = "".join(question.split()).strip("，,。？！?!")
    text = re.sub(r"^(?:请|那|继续|按|沿用|用|照)*(?:刚才|上次|之前|原来|相同|同样|同)(?:的)?口径[，,]?", "", text)
    text = text.removesuffix("呢")
    task = dict(previous["rate_task"])
    comparison = previous["comparison"]
    lag = comparison["lag"]
    probe = previous["probe_required"]
    if "pending_rate" in previous:
        resolved = resolve_pending(text, comparison, previous["pending_rate"])
        if not resolved:
            raise NeedsInput("请提供同比、环比或基准年月。")
        task["periods"] = [resolved["baseline"], resolved["target"]]
        lag = resolved["lag"]
        text = ""
    if match := STATE.fullmatch(text):
        task["buyer_state"] = match[1].upper()
    elif RESET.fullmatch(text):
        task["buyer_state"] = None
    elif re.fullmatch(r"(?:只看|仅看|仅限).{1,12}", text):
        raise NeedsInput("请提供两字母买家州代码，例如 SP。当前调查不能确认其他地区筛选。")
    elif direction := re.fullmatch(r"(?:改查|改成|改为|换成|看)(上升|下降)", text):
        task["direction"] = "up" if direction[1] == "上升" else "down"
    elif text in {"不用复查", "不要复查", "不剔除重点组", "去掉重点组复查", "剔除重点组复查"}:
        probe = not text.startswith("不")
    elif text in {"反过来", "反过来比较", "交换两个月"}:
        task["periods"], lag = task["periods"][::-1], None
    elif text not in {"", "再算一次", "再查一次", "重新计算", "重新调查", "再查", "再算"}:
        if not (explicit_months(text) or re.search("同比|环比|上个?月", text)):
            return None
        try:
            resolved = follow_periods(text, explicit_months(text), comparison)
        except NeedsInput as exc:
            if exc.resume_scope and "pending_goal" in exc.resume_scope:
                exc.resume_scope = {**previous, "pending_rate": exc.resume_scope["pending_goal"]}
            raise
        if not resolved:
            return None
        base, target, lag = resolved["baseline"], resolved["target"], resolved["lag"]
        if len(base) == 2:
            base = earlier(target, (int(target[-2:]) - int(base)) % 12 or 12)
        task["periods"] = [base, target]
    # 仅从上一轮已通过核验的结构化状态继承。当前轮的 SQL 和证据从头计算。
    task["carry"] = {"lag": lag, "path": previous["factor_path"], "probe": probe}
    task["probe_request"] = ""
    return task


def scope_only(question: str, previous: dict) -> bool:
    try:
        return follow_rate(question, previous) is not None
    except NeedsInput:
        return True
