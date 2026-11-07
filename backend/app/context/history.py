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
