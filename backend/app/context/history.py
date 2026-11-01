"""在字符预算内选取连续的最近问答，不拆开一问一答。"""

from collections.abc import Callable


def recent_messages(newest_first: list[tuple[str, str]], max_chars: int,
                    compact: Callable[[str], str] | None = None) -> list[dict]:
    selected = []
    for question, answer in newest_first:
        size = len(question) + len(answer)
        if size > max_chars:
            if not selected and compact:
                summary = compact(answer)
                label = "上轮任务范围（已压缩）"
                if summary and len(label) + len(summary) <= max_chars:
                    selected.append((label, summary))
            break
        selected.append((question, answer))
        max_chars -= size

    messages = []
    for question, answer in reversed(selected):
        messages.append({"role": "user", "content": question})
        messages.append({"role": "assistant", "content": answer})
    return messages


def fold_tool_messages(messages: list[dict], max_chars: int) -> list[dict]:
    """把单次运行内最早的工具结果折叠成占位符，保留消息结构和最近结果。

    只影响发给模型的内容；调用方应传入副本，证据与检查点仍保存原文。
    """
    if max_chars < 1:
        raise ValueError("上下文上限必须为正整数")
    total = sum(len(m.get("content") or "") for m in messages if m["role"] == "tool")
    if total <= max_chars:
        return list(messages)
    folded = [dict(m) for m in messages]
    # 从最早的工具结果开始折叠，直到总量不超过上限。
    for item in folded:
        if total <= max_chars:
            break
        if item["role"] != "tool":
            continue
        content = item.get("content") or ""
        placeholder = _folded(content)
        if content == placeholder:
            continue
        total -= len(content) - len(placeholder)
        item["content"] = placeholder
    return folded


def _folded(content: str) -> str:
    """生成折叠占位符，保留 evidence_id 与原名以便模型继续引用。"""
    import json

    placeholder = '{"ok": true, "summary": "（较早的工具结果已折叠，完整内容见证据）"}'
    try:
        payload = json.loads(content)
    except (ValueError, TypeError):
        return placeholder
    if not isinstance(payload, dict):
        return placeholder
    keep = {"evidence_id": payload["evidence_id"]} if "evidence_id" in payload else {}
    if "ok" in payload:
        keep["ok"] = payload["ok"]
    keep["summary"] = "（较早的工具结果已折叠，完整内容见证据" + (
        f" {payload['evidence_id']}" if "evidence_id" in payload else "") + "）"
    return json.dumps(keep, ensure_ascii=False)
