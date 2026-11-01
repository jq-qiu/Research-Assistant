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

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

# 工作台只允许本机访问，容器端口需显式映射到宿主本机地址。
CMD ["uv", "run", "--locked", "python", "-X", "utf8", "-m", "app.api"]
