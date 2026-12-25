"""四列归因：把一道题的交付结果拆成理解、计算、调查路径、报告四列。

每列只有三种结论：passed / failed / not_applicable（缺数据时用 not_available）。
任一列 failed 就说明这道题在该维度上失败，四列互不替代。
"""

from trajectory import Expectation, match


COLUMNS = ("understanding", "execution", "trajectory", "report")


def _col(value, detail=""):
    if value not in {"passed", "failed", "not_applicable", "not_available"}:
        raise ValueError(value)
    return {"result": value, "detail": detail}


def classify(result, expectation: Expectation | None = None, *, expected_value=None,
             report_check=None, execution_check=None):
    """从一次运行结果生成四列结论。

    - understanding：是否在查询前正确理解/澄清了任务（缺字段时应先澄清）
    - execution：查询与统计是否得到期望值
    - trajectory：调查顺序是否符合 expectation
    - report：报告是否可核对（报告检查为 None 时用 not_applicable）
    """
    if result is None:
        return {name: _col("not_available", "无运行结果") for name in COLUMNS}

    # 理解：缺字段题应在取证前澄清并点出缺失字段；其他题以是否有证据为前提。
    if result.status == "needs_input" and not getattr(result, "evidence", None):
        understanding = _col("passed", "在查询前要求澄清")
        execution = _col("not_applicable", "先澄清再执行")
        trajectory = _col("not_applicable", "未进入执行")
        report = _col("not_applicable", "未交付报告")
        return {"understanding": understanding, "execution": execution,
                "trajectory": trajectory, "report": report}

    # 进入执行不代表理解正确：执行结果是独立的证据。只有 completed 才说明理解与执行都没被流程拦下。
    if result.status == "completed":
        understanding = _col("passed", "进入执行并完成")
    elif result.status == "failed":
        reason = getattr(result, "reason", "") or ""
        understanding = _col("failed", f"流程失败：{reason}") if reason in {
            "invalid_plan", "task_mismatch", "protocol_error", "invalid_verdict"} else _col("passed", "进入执行")
    else:
        understanding = _col("failed", f"未完成：{result.status}")
    if execution_check is not None:
        # 期望值形状不适合直接比较时，交给调用方的独立判据函数（返回 (bool, detail)）。
        ok, detail = execution_check(result)
        execution = _col("passed" if ok else "failed", detail)
    elif expected_value is None:
        execution = _col("not_available", "没有独立期望值")
    else:
        actual = _actual_value(result)
        execution = _col("passed", "与独立期望一致") if actual == expected_value else _col(
            "failed", f"实际 {actual!r} 与期望 {expected_value!r} 不一致")

    if expectation is None:
        trajectory = _col("not_applicable", "未提供路径约束")
    else:
        names = [{"name": e.get("name"), "arguments": e.get("arguments", {})}
                 for e in (getattr(result, "evidence", None) or [])]
        ok, reason = match(names, expectation)
        trajectory = _col("passed", "轨迹符合要求") if ok else _col("failed", reason)

    if report_check is None:
        report = _col("not_applicable", "未提供报告检查")
    else:
        error = report_check(result)
        report = _col("passed", "报告可核对") if not error else _col("failed", error)

    # 只有全部执行成功才算交付；失败时报告列应记为失败而不是通过。
    if result.status != "completed" and report["result"] == "passed":
        report = _col("failed", f"未交付完成：{result.status}/{result.reason}")
    return {"understanding": understanding, "execution": execution,
            "trajectory": trajectory, "report": report}


def _actual_value(result):
    evidence = getattr(result, "evidence", None) or []
    if not evidence:
        return None
    data = evidence[-1].get("data", {})
    if "rows" in data:
        return [list(row) for row in data["rows"]]
    if "values" in data:
        return data["values"]
    return data


def summary(rows):
    """把多题的四列结论汇总成计数，不计算总体正确率。"""
    counts = {name: {} for name in COLUMNS}
    for row in rows:
        for name in COLUMNS:
            result = row[name]["result"]
            counts[name][result] = counts[name].get(result, 0) + 1
    return counts
