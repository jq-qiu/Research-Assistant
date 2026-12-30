# 可选的整体运行镜像；默认对话模型仍走本机 WorkBuddy 桥接。
# 容器内访问宿主桥接时需用 LLM_ALLOWED_BASES 放行目标地址（见 backend/.env.example）。
FROM python:3.12-slim

RUN pip install --no-cache-dir uv

WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev

# 保持仓库相对布局，服务按父目录定位 frontend/dist 与 examples。
COPY backend/app ./app
COPY frontend/dist /app/frontend/dist
COPY examples /app/examples

ENV PYTHONUNBUFFERED=1 \
    INSIGHTAGENT_HOST=0.0.0.0 \
    INSIGHTAGENT_PORT=8000
# 服务默认只监听 127.0.0.1，容器内需显式放开；访问入口仍受服务端 Host 白名单限制，
# 需从宿主机以 http://localhost:8000 打开（-p 127.0.0.1:8000:8000）。
RUN useradd --create-home --uid 10001 insightagent \
    && mkdir -p /app/.insightagent/web \
    && chown -R insightagent:insightagent /app/.insightagent
USER insightagent
EXPOSE 8000

# 直接使用已同步的虚拟环境，运行期不再调用 uv，也不需要写权限。
CMD [".venv/bin/python", "-X", "utf8", "-m", "app.api"]
