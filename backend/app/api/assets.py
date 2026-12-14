"""工作台资源按内容标记版本，避免新页面执行旧缓存脚本。

前端由 Vite 构建到 `frontend/dist`。入口 index.html 里的 `/assets/...` 引用会附上文件内容的
短哈希；即使部署时文件名没变（例如换了构建配置），浏览器也不会继续使用旧缓存。
"""

from hashlib import sha256
from pathlib import Path
import re

from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope


ASSET = re.compile(r'((?:src|href)=")(/[^"?]+\.(?:js|css|mjs))(")')


class WorkbenchFiles(StaticFiles):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("check_dir", False)
        super().__init__(*args, **kwargs)

    async def get_response(self, path: str, scope: Scope) -> Response:
        directory = Path(self.directory)
        if scope["method"] in {"GET", "HEAD"} and path in {".", "index.html"}:
            document_path = directory / "index.html"
            if not document_path.is_file():
                return HTMLResponse(
                    "前端尚未构建。请在 frontend 目录执行 npm ci && npm run build。",
                    status_code=503, headers={"Cache-Control": "no-cache"})
            document = document_path.read_text(encoding="utf-8")

            def version(match: re.Match) -> str:
                asset = directory / match.group(2).lstrip("/")
                if not asset.is_file():
                    return match.group(0)
                digest = sha256(asset.read_bytes()).hexdigest()[:16]
                return f"{match.group(1)}{match.group(2)}?v={digest}{match.group(3)}"

            return HTMLResponse(ASSET.sub(version, document), headers={"Cache-Control": "no-cache"})
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response
