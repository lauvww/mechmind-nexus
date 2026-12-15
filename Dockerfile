# 机理智枢：单进程 FastAPI + SQLite + 本地向量检索。
#
# 两段构建：node 只用来产出 web/dist，运行镜像不带 node 与前端源码。
# 数据与模型都不进镜像，运行时挂卷（见 compose.yaml），镜像约 500 MB。

# ---------- 1. 前端产物 ----------
FROM node:20-alpine AS web
WORKDIR /build
# 先只拷依赖清单：改业务代码不会让 npm ci 失效
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# ---------- 2. 运行时 ----------
FROM python:3.12-slim

# 数值库线程固定 1：向量矩阵乘只有 21,523×384 这个量级，开满核全是同步开销
# （实测单次查询 1,143 ms CPU → 46 ms）。见 docx/DEPLOY.md「运行参数」。
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    # app 包在 server/ 下：让容器里的 `python -m pytest` 与运维脚本都能直接 import app
    PYTHONPATH=/app/server

WORKDIR /app

# 依赖单独一层：只改业务代码时不会重装。
# 镜像源可通过 --build-arg PIP_INDEX_URL=... 覆盖（默认 PyPI 官方）。
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY server/requirements.txt server/
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" -r server/requirements.txt

# 服务端代码 + 运维脚本（结构迁移、索引构建都要在容器里跑）
COPY server/ server/
COPY scripts/ops/ scripts/ops/
COPY scripts/migrations/ scripts/migrations/

# 前端产物：必须存在。缺了 FastAPI 会静默跳过 SPA 托管，表现是「API 全通、页面 404」
COPY --from=web /build/dist web/dist
RUN test -f web/dist/index.html || (echo "web/dist 缺失，前端构建阶段失败" && exit 1)

# 非 root 运行。server/data 是挂载点，属主见 docx/DEPLOY.md「Docker」
RUN useradd --create-home --uid 10001 mechmind \
 && mkdir -p server/data \
 && chown -R mechmind:mechmind server/data
USER mechmind

EXPOSE 8000

# slim 镜像没有 curl，用 Python 探活
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3).status == 200 else 1)"

CMD ["python", "-m", "uvicorn", "app.main:app", "--app-dir", "server", "--host", "0.0.0.0", "--port", "8000"]
