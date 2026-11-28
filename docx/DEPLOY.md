# 机理智枢 · 部署与运行

> 路线 C 自建精简单体：无 Redis、无 PostgreSQL、无 Celery、无 Docker。
> SQLite 单文件 + 单进程 uvicorn + FastAPI 托管前端静态产物。

## 1. 目标环境

| 项 | 要求 |
|---|---|
| 系统 | Linux / Windows（WSL2）/ macOS |
| Python | 3.12+，**项目根单一 `.venv`** |
| Node.js | 20+（只构建前端时需要；提交版可预置 `web/dist`） |
| 数据库 | 无外部服务（SQLite 单文件，首次启动自动建表） |
| 缓存/队列 | 无 |

## 2. 启动

```bash
# 依赖（在项目根）
python3 -m venv .venv
.venv/bin/pip install -r server/requirements.txt

# 配置
cp server/.env.example server/.env      # 填 JWT_SECRET 与管理员账号；LLM key 可在管理端录入

# 一键重启（按端口找旧进程、拉起、健康检查）
bash scripts/ops/restart_api.sh

# 手动启动
cd server && ../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

已有数据库升级时，**先备份**，再显式执行版本化结构迁移（应用启动不再隐式迁移）：

```bash
.venv/bin/python scripts/migrations/apply_light_migrations.py --status
.venv/bin/python scripts/migrations/apply_light_migrations.py
```

全新数据库无需此步：`create_all` 会按模型创建表与用户名唯一索引。

前端：

```bash
cd web
npm install
npm run dev        # http://localhost:5173，/api 代理到 8000
npm run build      # 产出 web/dist，由 FastAPI 静态托管
```

生产访问 **`http://localhost:8000`**（或部署机实际域名）。认证使用 `Authorization: Bearer` + localStorage，
不使用 cookie；127.0.0.1 与 localhost 的差异只会影响 CORS/代理配置，不会导致“登录后掉线”。

## 3. 环境变量（`server/.env`，不提交）

| 变量 | 说明 |
|---|---|
| `MECHMIND_JWT_SECRET` | 建议显式配置 ≥32 字符；留空时首次启动生成 `server/data/.jwt_secret`（0600）。同时用于 LLM key 的 Fernet 派生密钥 |
| `MECHMIND_DB_PATH` | SQLite 路径，默认 `server/data/mechmind.db` |
| `MECHMIND_UPLOAD_DIR` | 上传目录，默认 `server/data/uploads` |
| `MECHMIND_ADMIN_EMAIL` / `MECHMIND_ADMIN_PASSWORD` | 首次启动创建的管理员；口令留空时生成一次性随机密码并打印到控制台 |
| `MECHMIND_EMBEDDING_ENABLED` | 本地向量检索开关，默认 `true`；`false` 时退回纯 BM25 |
| `MECHMIND_EMBEDDING_MODEL_DIR` | 模型目录，默认 `models/granite-embedding-97m-multilingual-r2` |
| `MECHMIND_LLM_BASE_URL` / `_API_KEY` / `_MODEL_*` | LLM 兜底配置；生产建议在管理端加密入库 |

无任何 LLM 配置时进入**降级模式**：页面全部可用，资源生成走知识库原文模板并明确标注。

## 4. 本地向量检索

```bash
# 下载模型（117.8 MB，带 sha256 校验；HF 直连不通时走代理）
.venv/bin/python scripts/ops/cli.py model-fetch

# 全量建/重建索引；内容增删后必跑（增量续跑，按 content_hash 跳过未变内容）
.venv/bin/python scripts/ops/cli.py index-build --all

# 状态：按课程列出已建/总数
.venv/bin/python scripts/ops/cli.py index-status
```

当前规模 12,800 条内容，全量重建实测约 65 分钟（本机 3.9 GB 内存、batch=1、约 3 块/秒）。
`mm_chunk_vector` 为空时检索静默退回 BM25，日志有 `向量检索不可用`。

阈值（`server/app/services/knowledge/evidence.py` 的 `THRESHOLDS`）是在当前语料上标定的，
**语料显著扩充后必须重跑**：

```bash
.venv/bin/python scripts/ops/cli.py evidence-scan --scan
.venv/bin/python scripts/ops/cli.py evidence-scan --frozen   # 标定后复跑验证
```

## 5. 运维注意

- 知识内容只接受 Markdown / 纯文本：`POST /api/v1/mechmind/knowledge/chunks`（或 `/chunks/upload`）。
  **PDF 需先在离线阶段转成 Markdown 并清理页眉页脚、OCR 噪声**——直接入库会污染检索。
  正文按 Markdown 标题切块、按 `content_hash` 合并完全重复内容，再按需重建向量。
  只改正文不重建向量，语义检索仍是旧向量（BM25 即时生效）。
- 教师上传 STEP/IGES/STL：`POST /api/v1/mechmind/assets3d/convert` 由服务端转成 GLB 并登记媒体，
  返回的 `media.media_uuid` 作为 `glb_path`、`manifest` 可直接填入编辑器。CAD 依赖延迟导入。
- 知识库 v2 结构迁移在 `scripts/migrations/migrate_knowledge_v2.py`（已执行；幂等，`--dry-run`/`--apply`，备份写 `/tmp`）。
- 结构迁移在 `scripts/migrations/apply_light_migrations.py`（版本表 `mm_schema_migration`，逐条事务、可重复执行）。
- 删除媒体前系统会同时检查 `MediaFile` 与 `Asset3D` 引用；被引用时返回 409。
  内容寻址下多条媒体记录可能共享同一 `stored_path`，不要手工按路径删文件。
- **不要重造 `apply_ocr_fixes.py` 这类单字 key 替换脚本**：它的历史单字 key 曾把全库 36,529 处文本
  打成「（见图）」。清洗规则必须带上下文校验。
- 测试：`cd server && ../.venv/bin/python -m pytest -q`。
- 前端类型检查：`cd web && node_modules/.bin/vue-tsc --noEmit --noUnusedLocals --noUnusedParameters`。

## 6. 目录约定

```text
server/                FastAPI 单体
  app/api/             路由
  app/models/          SQLModel 模型
  app/services/        knowledge · agents · llm · assets3d · resources
  app/core/            security · deps · sse
  tests/               pytest + fixtures/ + assets3d/ 验收脚本
web/                   Vue 3 + Element Plus + Vite
assets3d/              内置 3D 库（models/ 与 manifests/）
models/                本地 embedding 模型
scripts/               dev 不入库；ops 与 migrations 入库
  dev/                 corpus（特定教材批次）· assets3d（特定零件修复）· utils
  ops/                 cli.py · restart_api.sh · checks · database · embedding · indexing
  migrations/          结构迁移 + 一次性数据迁移
docx/                  技术方案与项目管理文档
```

生产运维命令统一走 `scripts/ops/cli.py`；Scripts 可以调用 Server，Server 不导入 Scripts。