"""仅供一次性容器内运行，输入与结果通过标准流传输。"""

import ast
import contextlib
import json
import os
import sys
from pathlib import Path


def main():
    if not Path("/.dockerenv").is_file() or os.getuid() == 0:
        raise SystemExit("只允许在非特权 Docker 容器内运行")
    try:
        task = json.load(sys.stdin)
        tree = ast.parse(task["code"])
        if not tree.body or not isinstance(tree.body[-1], ast.Expr):
            raise SyntaxError
        # 统一使用最后一个表达式，不把打印内容当成结果。
        last = tree.body.pop()
        variables = {"rows": task["rows"]}
        with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink):
            exec(compile(tree, "<analysis>", "exec"), variables)
            result = eval(compile(ast.Expression(last.value), "<analysis>", "eval"), variables)
        output = json.dumps({"result": result}, allow_nan=False, ensure_ascii=False)
    except Exception as exc:
        output = json.dumps({"error": type(exc).__name__})
    print(output)


if __name__ == "__main__":
    main()
