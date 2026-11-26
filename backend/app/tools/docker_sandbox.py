"""显式启用的本地 Docker 分析进程。容器只接收所选数据副本，不共享宿主目录。"""

import asyncio
import json
import os
import tempfile
from contextlib import suppress
from uuid import uuid4

from .base import ToolError
from .sandbox import _HINTS


IMAGE = "insightagent-analysis:1"
_LIMIT = 16 * 1024
_OPTIONS = (
    "--rm", "--interactive", "--pull=never", "--network=none", "--read-only",
    "--cap-drop=ALL", "--security-opt=no-new-privileges=true", "--user=65534:65534",
    "--pids-limit=32", "--cpus=1", "--memory=384m", "--memory-swap=384m",
    "--ulimit=cpu=4:5", "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m", "--log-driver=none",
)


async def _exchange(process, request: bytes) -> bytes:
    process.stdin.write(request)
    await process.stdin.drain()
    process.stdin.close()
    try:
        await process.stdout.readexactly(_LIMIT + 1)
    except asyncio.IncompleteReadError as exc:
        return exc.partial
    raise ToolError("容器输出过大，请只返回少量数值。")


async def _cleanup(cli, name: str, process, env: dict[str, str]):
    # 只结束本次随机命名的容器。取消客户端等待不会自动终止容器。
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()
        # 清空客户端管道时即使连接已经断开，也要继续清理容器。
        with suppress(OSError, TimeoutError):
            async with asyncio.timeout(1):
                await process.communicate()
    removal = await asyncio.create_subprocess_exec(
        *cli, "rm", "--force", name, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, env=env,
    )
    try:
        async with asyncio.timeout(4):
            await removal.wait()
    except TimeoutError:
        removal.kill()
        await removal.wait()
        raise ToolError("容器清理超时，请检查本地 Docker 服务。") from None


async def run_docker(code: str, rows: list[dict]) -> object:
    name = "insightagent-" + uuid4().hex
    request = json.dumps({"code": code, "rows": rows}, ensure_ascii=False).encode()
    # 空配置隔离用户的远程上下文和自动代理配置。禁止自动拉取镜像。
    with tempfile.TemporaryDirectory() as config:
        cli = ("docker", "--config", config, "--context", "default")
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("DOCKER_")}
        try:
            process = await asyncio.create_subprocess_exec(
                *cli, "run", "--name", name, *_OPTIONS, IMAGE,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=_LIMIT, env=env,
            )
        except OSError:
            raise ToolError("本机未能启动 Docker，未执行代码。") from None
        try:
            async with asyncio.timeout(8):
                response = await _exchange(process, request)
                if await process.wait() != 0:
                    raise ToolError("容器未正常完成，请检查本地 Docker、分析镜像及资源限制。")
        except (BrokenPipeError, ConnectionResetError):
            raise ToolError("容器输入中断，请检查 Docker 服务和分析镜像。") from None
        finally:
            if process.returncode != 0:
                await _cleanup(cli, name, process, env)

    try:
        payload = json.loads(response)
    except (ValueError, RecursionError):
        raise ToolError("容器没有返回有效的 JSON 计算结果。") from None
    if not isinstance(payload, dict) or set(payload) != {"result"}:
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, str) and error in _HINTS:
            raise ToolError(f"容器 {error}。{_HINTS[error]}")
        raise ToolError("容器计算失败，请检查代码并返回普通 Python 数字或字典。")
    return payload["result"]
