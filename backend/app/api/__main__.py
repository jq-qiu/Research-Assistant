"""启动本机单进程演示服务。"""

import os

import uvicorn

from .server import create_app


def bind() -> tuple[str, int]:
    """默认只监听回环地址；容器部署用环境变量显式放开。

    只改绑定地址，不改 Host 白名单：浏览器仍须用 localhost / 127.0.0.1 访问。
    """
    host = os.environ.get("INSIGHTAGENT_HOST", "127.0.0.1").strip() or "127.0.0.1"
    raw = os.environ.get("INSIGHTAGENT_PORT", "8000").strip() or "8000"
    try:
        port = int(raw)
    except ValueError:
        raise SystemExit("INSIGHTAGENT_PORT 必须是整数") from None
    if not 1 <= port <= 65535:
        raise SystemExit("INSIGHTAGENT_PORT 需在 1–65535 之间")
    return host, port


if __name__ == "__main__":
    host, port = bind()
    uvicorn.run(create_app(), host=host, port=port)
