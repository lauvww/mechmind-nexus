# 机理智枢 · 部署与运行

> 单进程 uvicorn + SQLite 单文件 + FastAPI 托管前端静态产物。
> 部署形态是**一个 Docker 容器**：无 Redis、无 PostgreSQL、无 Celery。

## 1. 环境要求

| 项 | 要求 |
|---|---|
| 宿主机 | Linux（开发机为 WSL2）/ macOS / Windows + Docker Desktop |
| Docker | 24+，含 `docker compose` 插件 |
| 数据库 | SQLite 单文件，首次启动自动建表 |
| 内存 | 建议 ≥ 4 GB（索引峰值约 1.3 GB + 模型 0.4 GB） |

宿主机**不需要**装 Python 或 Node：两者都在镜像里，`web/dist` 由构建阶段产出。

## 2. 启动

```bash
cp server/.env.example server/.env      # 填 JWT_SECRET 与管理员账号
sudo chown -R 10001:10001 server/data   # 容器以 UID 10001 运行，挂载目录要可写

docker compose up -d --build            # 构建并启动
docker compose ps                       # 状态（healthy 即就绪）
docker compose logs -f api              # 日志
docker compose down                     # 停止并移除容器（数据在挂载卷里，不丢）
```

访问 `http://localhost:8000`。认证用 `Authorization: Bearer` + localStorage，不用 cookie。

日常开发也是同一个循环：

```bash
docker compose up -d --build                                # 改完代码重建（依赖层有缓存，约 20 秒）
docker compose run --rm --no-deps api python -m pytest -q    # 跑测试
```

更快的迭代用开发叠加文件——把 `server/` 挂进容器，改完不用重建，`--reload` 直接生效：

```bash
docker compose -f compose.yaml -f compose.dev.yaml up -d
docker compose -f compose.yaml -f compose.dev.yaml run --rm --no-deps api python -m pytest -q
```

前端不在挂载范围（镜像里是构建产物）：改前端仍然要 `docker compose build`，构建阶段会先跑
`vue-tsc --noEmit` 再 `vite build`，**类型错误会让构建失败**，不会把有问题的产物带进容器。

## 3. 结构迁移

应用启动不隐式迁移，升级代码后显式执行（幂等、逐条事务）：

```bash
docker compose run --rm api python scripts/migrations/apply_light_migrations.py --status
docker compose run --rm api python scripts/migrations/apply_light_migrations.py
```

迁移的破坏性步骤与开关：

- **v13 删除旧画像对话表 `mm_profile_message`**：执行即丢弃。脚本会先把非空表导出到
  `$MECHMIND_MIGRATION_BACKUP_DIR`（默认 `/tmp/opencode/mm_migration_backups`）；需要保留
  时加 `--keep-profile-messages` 跳过删除。
- **v22 删除 `mm_content_block`**：表为空直接删；非空时必须显式加 `--purge-content-blocks`
  才会导出并删除，否则迁移明确失败。
- **v19 / v20 / v21**（`order_index`、课程 owner、`group_label`）都是幂等数据回填，可重复执行。
- **pre-v7 旧库**：v11 建 `content_hash` 唯一索引前会先按正文回填哈希；若仍有重复，
  先合并或删除重复正文再重跑。

全新数据库无需此步：`create_all` 会按模型建表并创建用户名唯一索引。

## 4. 挂载、权限与内存

| 宿主 | 容器 | 内容 |
|---|---|---|
| `./server/data` | `/app/server/data` | `mechmind.db`、`uploads/`、`.jwt_secret` |
| `./models` | `/app/models` | `granite-embedding-97m-multilingual-r2/`（118 MB） |

- 镜像里**没有**数据库、上传文件与模型，重建镜像不丢数据。
- `server/.env` 里的相对路径（`data/mechmind.db`、`../models/...`）正好对得上两个挂载点，
  **不用改**。
- `.jwt_secret` 在 `server/data` 里，同时是 LLM 供应商 Key 的派生密钥：这个目录丢了，
  管理端配的 Key 全部解不开。
- 容器内存上限 3 GB（`compose.yaml`）：超限只杀容器，不会把宿主机拖死。
- 端口只绑 `127.0.0.1:8000`；公网入口交给 Nginx/Caddy 反代并终止 TLS，且
  `client_max_body_size` 要 ≥ 60m（媒体上传 50 MB 上限）。

**开发机（WSL2）的代理**：Docker 拉镜像要经宿主机代理，而 WSL 默认网关每次重启都会变。
开发机上装了 `docker-proxy-refresh`（`/usr/local/bin`，开机由 `docker-proxy-env.service`
自动刷新 daemon 侧）；`docker build` 突然拉不到包时，跑一次它即可。

## 5. 环境变量（`server/.env`，不提交）

| 变量 | 说明 |
|---|---|
| `MECHMIND_JWT_SECRET` | ≥32 字符；留空时首次启动生成 `server/data/.jwt_secret`（0600），同时用于 LLM key 的 Fernet 派生密钥 |
| `MECHMIND_DB_PATH` | SQLite 路径，默认 `data/mechmind.db`（相对 `server/`） |
| `MECHMIND_UPLOAD_DIR` | 上传目录，默认 `data/uploads` |
| `MECHMIND_ADMIN_EMAIL` / `MECHMIND_ADMIN_PASSWORD` | 首次启动创建的管理员；口令留空时生成一次性随机密码并打印到日志 |
| `MECHMIND_EMBEDDING_ENABLED` | 本地向量检索开关，默认 `true`；`false` 退回纯 BM25 |
| `MECHMIND_EMBEDDING_MODEL_DIR` | 模型目录，默认 `../models/granite-embedding-97m-multilingual-r2`（相对 `server/`） |
| `MECHMIND_LLM_BASE_URL` / `_API_KEY` / `_MODEL_*` | LLM 兜底配置；生产建议在管理端加密入库 |

无任何 LLM 配置时进入**降级模式**：页面全部可用，资源生成走知识库原文模板并标注。

## 6. 向量索引

```bash
# 下载模型（约 118 MB，带 sha256 校验）；模型目录挂卷，下载会落到宿主 ./models
docker compose run --rm api python scripts/ops/cli.py model-fetch
docker compose run --rm api python scripts/ops/cli.py model-fetch --check

# 增量补建（按 content_hash 跳过未变内容）
docker compose run --rm api python scripts/ops/cli.py index-build --all

# 全量重建（语料大改或换模型后）
docker compose run --rm api python scripts/ops/cli.py index-build --all --rebuild

# 状态：已建 / 总数 / 是否与内容一致
docker compose run --rm api python scripts/ops/cli.py index-status
```

当前 21,523 条内容。本机实测空载约 20 块/秒，与 MinerU 等重任务并发时约 3 块/秒，
全量重建约 10–70 分钟。`mm_chunk_vector` 为空时检索退回 BM25，日志有 `向量检索不可用`。

### 运行参数（影响内存与 CPU）

| 参数 | 默认 | 说明 |
|---|---|---|
| `MECHMIND_EMBEDDING_THREADS` | 1 | 服务进程 ONNX 线程。单条查询用多线程更慢且空闲自旋，别调大；建索引用 `index-build --threads 8` |
| `OPENBLAS_NUM_THREADS` / `OMP_NUM_THREADS` | 1（镜像里已设） | 向量矩阵乘只有 9,844×384 量级，开满核全是同步开销 |

内存：一片课程范围的 BM25 索引约 **80 KB/条**（机械设计 9,844 条 ≈ 1.3 GB），进程缓存最多
保留 16 个范围；全库范围（学习助手）约 2.2 GB。并发首次访问同一门课不会重复构建（每个
范围一把构建锁），但不同课程会各自占一份。

阈值（`services/knowledge/evidence.py` 的 `THRESHOLDS`）在当前语料上标定，**语料显著变化后
必须重跑**。标定会写向量表，**必须指向数据库副本**：

```bash
cp server/data/mechmind.db /tmp/mechmind_dev.db
docker compose run --rm api python scripts/ops/cli.py evidence-scan --db /tmp/mechmind_dev.db --scan
```

容器内看到的 `/tmp` 是容器自己的临时目录，所以副本要么挂进容器，要么在宿主上跑这一步
（`evidence-scan` 只读代码与数据库，不依赖服务在跑）。

## 7. 运维注意

- 知识内容只接受 Markdown / 纯文本：`POST /api/v1/mechmind/knowledge/chunks/upload`。
  **PDF 需离线转 Markdown 并清理页眉页脚与 OCR 噪声**，前后端都拒绝直接入库。正文按标题
  切块、按 `content_hash` 合并完全重复内容。只改正文不重建向量时，语义检索仍是旧向量
  （BM25 即时生效）。
- 3D 资产只接受 GLB：先 `POST /api/media` 上传 GLB 拿到 `media_uuid`，再作为 `glb_path`
  建资产。**服务端不做 CAD 转换**，STEP/IGES/STL 需在建模软件里导出 GLB。
- 删除媒体前系统同时检查 `MediaFile` 与 `Asset3D` 引用，被引用返回 409；内容寻址下多条
  记录可能共享同一 `stored_path`，不要手工按路径删文件。
- **禁止再造单字 key 的全库替换脚本**：这类 key 会命中正常词内部，破坏范围不可控；清洗
  规则必须带上下文校验。
- 备份要覆盖三样：`server/data/mechmind.db`（用 `sqlite3 .backup`，不要直接 `cp` WAL 库）、
  `server/data/uploads/`、`server/data/.jwt_secret`。

## 8. 目录约定

```text
Dockerfile · compose.yaml · .dockerignore   部署入口
server/                FastAPI 单体
  app/api/             路由
  app/models/          SQLModel 模型
  app/services/        knowledge · agents · llm · assets3d · resources
  app/core/            security · deps · sse
  data/                SQLite 与上传目录（git 忽略，挂卷）
  tests/               pytest + fixtures
web/                   Vue 3 + Element Plus + Vite
assets3d/              GLB 与 manifest
models/                本地 embedding 模型（挂卷）
scripts/               dev 不入库；ops 与 migrations 入库
  dev/                 corpus（特定教材批次）· utils
  ops/                 cli.py · checks · database · embedding · indexing
  migrations/          结构迁移与一次性数据迁移
docx/                  技术方案与运维文档
```

运维命令统一走 `scripts/ops/cli.py`；Scripts 可以调用 Server，Server 不导入 Scripts。
