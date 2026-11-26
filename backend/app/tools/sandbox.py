"""一次工具调用只借用一个全新的受限 Python 会话。"""

from pydantic_monty import (
    AsyncMonty, CollectString, MontyError, MontyRuntimeError, MontySyntaxError,
)

from .base import ToolError


_HINTS = {
    "KeyError": "请按表结构核对列名或先初始化分组。",
    "TypeError": "原表单元格是字符串，汇总行的 value 已为数字，请核对数据类型。",
    "ValueError": "检查转换类型与空值处理。",
    "ZeroDivisionError": "检查分母，不能将未定义的比率当作零。",
    "SyntaxError": "请修复 Python 语法，最后一行写结果表达式。",
    "PermissionError": "禁止文件访问，只能使用 rows。",
    "ModuleNotFoundError": "请使用内置函数，不要导入外部库。",
    "TimeoutError": "计算超时，请简化循环。",
    "MemoryError": "内存或打印上限已触发，请减少中间数据且不要打印。",
}


async def run_python(code: str, rows: list[dict]) -> object:
    # 不挂载文件、不提供宿主函数和系统接口。只传值，写入副本不会改变原表。
    try:
        async with AsyncMonty(max_processes=1) as pool:
            async with pool.checkout(limits={
                "max_memory": 32 * 1024 * 1024,
                "max_feed_duration_secs": 1.0,
                "max_recursion_depth": 64,
                "max_total_sleep_secs": 0.0,
            }) as session:
                return await session.feed_run(code, inputs={"rows": rows},
                                              print_callback=CollectString(max_bytes=1024))
    except (MontyRuntimeError, MontySyntaxError) as exc:
        # 错误正文可能包含数据行、路径或人为拼接的指令，只暴露类型和行号。
        name = type(exc.exception()).__name__
        frames = exc.traceback()
        where = f"第 {frames[-1].line} 行" if frames else ""
        hint = _HINTS.get(name, "请检查变量、运算和结果格式。")
        raise ToolError(f"沙箱{where} {name}。{hint}") from None
    except MontyError:
        raise ToolError("隔离执行失败，请检查运行环境及返回类型。") from None
