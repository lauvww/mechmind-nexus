# 机理智枢 · 部署与运行

> 单进程 uvicorn + SQLite 单文件 + FastAPI 托管前端静态产物。
> 无 Redis、无 PostgreSQL、无 Celery、无 Docker。

## 1. 环境要求

| 项 | 要求 |
|---|---|
| 系统 | Linux / Windows（WSL2）/ macOS |
| Python | 3.12+，项目根单一 `.venv` |
| Node.js | 20+（仅构建前端；可预置 `web/dist`） |
| 数据库 | SQLite 单文件，首次启动自动建表 |

## 2. 启动

```bash
# 依赖（项目根）
python3 -m venv .venv
.venv/bin/pip install -r server/requirements.txt

# 配置
cp server/.env.example server/.env     # 填 JWT_SECRET 与管理员账号

# 启停（按端口找进程；幂等；健康检查通过才返回）
bash scripts/ops/api.sh start      # 启动
bash scripts/ops/api.sh stop       # 停止（TERM 10 秒不退再 KILL）
bash scripts/ops/api.sh restart    # 重启
bash scripts/ops/api.sh status     # PID / 运行时长 / 健康检查
bash scripts/ops/api.sh logs       # 跟踪日志

# 换端口 / 换日志文件
PORT=8001 MECHMIND_LOG=/tmp/mechmind-8001.log bash scripts/ops/api.sh start

# 手动启动
cd server && ../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

生产环境不要用上面的脚本：交给 systemd 或容器管理进程（本脚本只适合开发机）。
```

已有数据库升级时先备份，再显式执行版本化结构迁移（应用启动不再隐式迁移）：

```bash
.venv/bin/python scripts/migrations/apply_light_migrations.py --status
.venv/bin/python scripts/migrations/apply_light_migrations.py
```

迁移的破坏性步骤与开关：

- **v13 删除旧画像对话表 `mm_profile_message`**：执行即丢弃。脚本会先把
  非空表导出到 `$MECHMIND_MIGRATION_BACKUP_DIR`（默认
  `/tmp/opencode/mm_migration_backups`）；若需要保留，加
  `--keep-profile-messages` 跳过删除。文档不承诺恢复：该表是学习助手合并后
  的废弃数据。
- **v22 删除 `mm_content_block`**：表为空直接删；非空时必须显式加
  `--purge-content-blocks` 才会导出并删除，否则迁移明确失败。
- **v19 回填 `order_index`**（章节正文教材顺序）、**v20 回填课程 owner**
  （空 owner 归管理员）、**v21 回填 `group_label`**（工程力学理力/材力）
  都是幂等数据回填，可重复执行。
- **pre-v7 旧库**：v11 建 `content_hash` 唯一索引前会先按正文回填哈希；
  若仍有重复，先合并/删除重复正文再重跑。

全新数据库无需此步：`create_all` 会按模型建表并创建用户名唯一索引。

前端：

```bash
cd web
npm install
npm run dev        # :5173，/api 代理到 8000
npm run build      # 产出 web/dist，由 FastAPI 托管
```

访问 `http://localhost:8000`（或部署域名）。认证用 `Authorization: Bearer` + localStorage，
不用 cookie；127.0.0.1 与 localhost 的差异只影响 CORS/代理。

## 2.1 Docker（可选）

镜像里**不带**数据库、上传文件与向量模型，它们都靠挂载；镜像本身约 500 MB
（无 CAD 内核）。`Dockerfile`、`.dockerignore`、`compose.yaml` 在仓库根目录。

日常开发也用同一份镜像：

```bash
docker compose up -d --build          # 改完代码重建（依赖层有缓存，约 20 秒）
docker compose run --rm --no-deps api python -m pytest -q   # 跑测试
docker compose logs -f api            # 看日志
```

```bash
# ① 结构迁移（幂等；每次升级代码后都跑一次）
docker compose run --rm api python scripts/migrations/apply_light_migrations.py

# ② 起服务（首次启动会自动建表并创建管理员）
docker compose up -d

# ③ 建向量索引（导入新资料后；语料没变可跳过，全量约 1 小时）
docker compose run --rm api python scripts/ops/cli.py index-build --all

# 状态与日志
docker compose ps
docker compose logs -f api
```

挂载与权限：

| 宿主 | 容器 | 内容 |
|---|---|---|
| `./server/data` | `/app/server/data` | `mechmind.db`、`uploads/`、`.jwt_secret` |
| `./models` | `/app/models` | `granite-embedding-97m-multilingual-r2/`（118 MB） |

容器以 UID 10001 运行，bind mount 的属主必须能写，否则启动即失败：

```bash
sudo chown -R 10001:10001 server/data
```

`server/.env` 里的相对路径（`data/mechmind.db`、`../models/...`）正好对得上这两个
挂载点，**不用改**。`.jwt_secret` 也在 `server/data` 里——它同时是 LLM 供应商 Key
的派生密钥，这个目录丢了，管理端配的 Key 全部解不开。

内存上限设成 3 GB：课程索引峰值约 1.3 GB、嵌入模型约 0.4 GB；超限时只杀容器，
不会把宿主机拖死。公网部署时 Nginx 的 `client_max_body_size` 要 ≥ 60m
（媒体上传 50 MB 上限）。

**开发机（WSL2）的代理**：Docker 拉镜像要经宿主机代理，而 WSL 的默认网关每次重启
都会变。开发机上装了 `docker-proxy-refresh`（写到 `/usr/local/bin`，开机由
`docker-proxy-env.service` 自动刷新 daemon 侧）；如果 `docker build` 突然拉不到包，
跑一次 `docker-proxy-refresh` 即可。

## 3. 环境变量（`server/.env`，不提交）

| 变量 | 说明 |
|---|---|
| `MECHMIND_JWT_SECRET` | ≥32 字符；留空时首次启动生成 `server/data/.jwt_secret`（0600）。同时用于 LLM key 的 Fernet 派生密钥 |
| `MECHMIND_DB_PATH` | SQLite 路径，默认 `server/data/mechmind.db` |
| `MECHMIND_UPLOAD_DIR` | 上传目录，默认 `server/data/uploads` |
| `MECHMIND_ADMIN_EMAIL` / `MECHMIND_ADMIN_PASSWORD` | 首次启动创建的管理员；口令留空时生成一次性随机密码并打印 |
| `MECHMIND_EMBEDDING_ENABLED` | 本地向量检索开关，默认 `true`；`false` 退回纯 BM25 |
| `MECHMIND_EMBEDDING_MODEL_DIR` | 模型目录，默认 `../models/granite-embedding-97m-multilingual-r2`（相对 `server/` 解析） |
| `MECHMIND_LLM_BASE_URL` / `_API_KEY` / `_MODEL_*` | LLM 兜底配置；生产建议在管理端加密入库 |

无任何 LLM 配置时进入**降级模式**：页面全部可用，资源生成走知识库原文模板并标注。

## 4. 本地向量检索

```bash
# 下载模型（约 118 MB，带 sha256 校验）
.venv/bin/python scripts/ops/cli.py model-fetch
.venv/bin/python scripts/ops/cli.py model-fetch --check

# 增量补建（按 content_hash 跳过未变内容）
# --threads 默认 8：批量建索引才用多线程；服务进程默认 1（见「运行参数」）
.venv/bin/python scripts/ops/cli.py index-build --all

# 全量重建（语料大改或换模型后）
.venv/bin/python scripts/ops/cli.py index-build --all --rebuild

# 状态：已建 / 总数
.venv/bin/python scripts/ops/cli.py index-status
```

当前 21,523 条内容。本机实测空载约 20 块/秒，与 MinerU 等重任务并发时约 3 块/秒，
全量重建约 10–70 分钟。`mm_chunk_vector` 为空时检索退回 BM25，日志有 `向量检索不可用`。

### 运行参数（影响内存与 CPU）

| 参数 | 默认 | 说明 |
|---|---|---|
| `MECHMIND_EMBEDDING_THREADS` | 1 | 服务进程 ONNX 线程。单条查询用多线程更慢且空闲自旋，别调大；建索引用 `index-build --threads 8` |
| `OPENBLAS_NUM_THREADS` / `OMP_NUM_THREADS` | 1（`api.sh` 已设） | 向量矩阵乘只有 9,844×384 量级，开满核全是同步开销。用 systemd/容器部署时也要显式设成 1 |

内存：一片课程范围的 BM25 索引约 **80 KB/条**（机械设计 9,844 条 ≈ 1.3 GB），
进程缓存最多保留 16 个范围。全库范围（学习助手）约 2.2 GB。**按单进程预算至少 4 GB 内存**；
并发首次访问同一门课不会重复构建（每个范围一把构建锁），但不同课程会各自占一份。

阈值（`services/knowledge/evidence.py` 的 `THRESHOLDS`）在当前语料上标定，**语料显著
变化后必须重跑**：

标定脚本会写向量表，**必须指向数据库副本，不能指向生产库**：

```bash
cp server/data/mechmind.db /tmp/mechmind_dev.db
.venv/bin/python scripts/ops/cli.py evidence-scan --db /tmp/mechmind_dev.db --scan
.venv/bin/python scripts/ops/cli.py evidence-scan --db /tmp/mechmind_dev.db --frozen
```

## 5. 运维注意

- 知识内容只接受 Markdown / 纯文本：`POST /api/v1/mechmind/knowledge/chunks/upload`。
  **PDF 需离线转 Markdown 并清理页眉页脚与 OCR 噪声**，前后端都拒绝直接入库。
  正文按标题切块、按 `content_hash` 合并完全重复内容。只改正文不重建向量，语义检索仍是
  旧向量（BM25 即时生效）。
- 3D 资产只接受 GLB：先 `POST /api/media` 上传 GLB 拿到 `media_uuid`，再作为
  `glb_path` 建资产。**服务端不做 CAD 转换**，STEP/IGES/STL 需在建模软件里导出 GLB。
- 结构迁移：`scripts/migrations/apply_light_migrations.py`（版本表 `mm_schema_migration`，
  逐条事务、可重复执行）；知识库 v2 数据迁移 `scripts/migrations/migrate_knowledge_v2.py`
  （已执行，幂等，`--dry-run`/`--apply`）。
- 删除媒体前系统同时检查 `MediaFile` 与 `Asset3D` 引用，被引用返回 409；内容寻址下多条
  记录可能共享同一 `stored_path`，不要手工按路径删文件。
- **禁止再造单字 key 的全库替换脚本**：这类 key 会命中正常词内部，破坏范围不可控；
  清洗规则必须带上下文校验。
- 测试与类型检查：

```bash
cd server && ../.venv/bin/python -m pytest -q
cd web && node_modules/.bin/vue-tsc --noEmit --noUnusedLocals --noUnusedParameters
cd web && npm run build
```

## 6. 目录约定

```text
server/                FastAPI 单体
  app/api/             路由
  app/models/          SQLModel 模型
  app/services/        knowledge · agents · llm · assets3d · resources
  app/core/            security · deps · sse
  data/                SQLite 与上传目录（git 忽略）
  tests/               pytest + fixtures/ + assets3d/ 验收脚本
web/                   Vue 3 + Element Plus + Vite
assets3d/              GLB 与 manifest
models/                本地 embedding 模型
scripts/               dev 不入库；ops 与 migrations 入库
  dev/                 corpus（特定教材批次）· assets3d（特定零件修复）· utils
  ops/                 api.sh · cli.py · checks · database · embedding · indexing
  migrations/          结构迁移与一次性数据迁移
docx/                  技术方案与运维文档
```

运维命令统一走 `scripts/ops/cli.py`；Scripts 可以调用 Server，Server 不导入 Scripts。