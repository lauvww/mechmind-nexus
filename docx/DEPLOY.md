# 机理智枢 · 部署与运行

> 单进程 uvicorn + SQLite 单文件 + FastAPI 托管前端静态产物。
> 部署形态是**一个 Docker 容器**：无 Redis、无 PostgreSQL、无 Celery。

## 1. 环境要求

| 项 | 要求 |
|---|---|
| 宿主机 | Linux（开发机为 WSL2）/ macOS / Windows + Docker Desktop |
| Docker | 24+，含 `docker compose` 插件 |
| 数据库 | SQLite 单文件，首次启动自动建表 |
| 内存 | 建议 ≥ 2 GB（完整混合检索峰值约 0.6 GB，含 Granite 模型） |

宿主机**不需要**装 Python 或 Node：两者都在镜像里，`web/dist` 由构建阶段产出。

## 2. 启动

```bash
cp server/.env.example server/.env      # 填 JWT_SECRET 与管理员账号
mkdir -p server/data                    # 克隆里已有 .gitkeep；保险起见再建一次
sudo chown -R 10001:10001 server/data   # 容器以 UID 10001 运行，挂载目录要可写

docker compose up -d --build            # 构建并启动
docker compose ps                       # 状态：healthy 表示进程已起（见下方说明）
docker compose logs -f api              # 日志
docker compose down                     # 停止并移除容器（数据在挂载卷里，不丢）
```

访问 `http://localhost:8000`。认证用 `Authorization: Bearer` + localStorage，不用 cookie。

`healthy` 只代表进程存活（`/api/health` 不查数据库）：建表失败时进程根本起不来，所以这个探针
能挡住「数据目录不可写」；但数据库被锁、磁盘写满这类运行期故障它看不出来，别把它当就绪探针。

日常开发也是同一个循环：

```bash
docker compose up -d --build                                # 改完代码重建（依赖层有缓存，约 20 秒）
docker compose run --rm --no-deps api python -m pytest -q    # 跑测试
```

`rank-bm25` 已从生产依赖移除，只作为离线一致性基准的测试依赖
（`server/requirements-test.txt`）。镜像默认不装它，`test_fts_index.py` 会
`importorskip` 跳过基准用例；要跑完整 338 条测试，先在容器里
`pip install -r server/requirements-test.txt`（运行时依赖按 `requirements.txt` 已装好），
或直接用带测试依赖的开发镜像。

更快的迭代用开发叠加文件——把 `server/app`、`server/tests`、`server/data` 挂进容器，改完
不用重建，`--reload` 直接生效：

```bash
docker compose -f compose.yaml -f compose.dev.yaml up -d
docker compose -f compose.yaml -f compose.dev.yaml run --rm --no-deps api python -m pytest -q
```

开发容器的用户仍是镜像里的 **10001**（与生产一致），所以写出的 DB、uploads、`.jwt_secret`
属主不变，切回生产不会不可写；代码目录只读挂载，`__pycache__` 与 `.pytest_cache` 都关掉了。
`server/.env` 不挂进去——密钥本来就由 `env_file` 注入，而宿主那份是 0600，容器里的 10001 读不到。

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
- LLM 供应商 Key 的加密密钥来自 `settings.jwt_secret`，**优先级是显式
  `MECHMIND_JWT_SECRET` > `server/data/.jwt_secret`**：`.env` 里填了 JWT_SECRET 时，
  落盘文件根本不会被读。备份必须覆盖**实际生效的那个**；换了密钥，管理端已存的 Key 全部解不开。
- 容器内存上限 3 GB（`compose.yaml`）：超限只杀容器，不会把宿主机拖死。
- 端口只绑 `127.0.0.1:8000`；公网入口交给 Nginx/Caddy 反代并终止 TLS，且
  `client_max_body_size` 要 ≥ 60m（媒体上传 50 MB 上限）。

**开发机（WSL2）的代理**：Docker 拉镜像要经宿主机代理，而 WSL 默认网关每次重启都会变。
开发机上装了 `docker-proxy-refresh`（`/usr/local/bin`，开机由 `docker-proxy-env.service`
自动刷新 daemon 侧）；`docker build` 突然拉不到包时，跑一次它即可。

## 5. 环境变量（`server/.env`，不提交）

| 变量 | 说明 |
|---|---|
| `MECHMIND_JWT_SECRET` | ≥32 字符；同时用于签发 JWT 与派生 LLM key 的 Fernet 密钥。留空时首次启动生成 `server/data/.jwt_secret`（0600）；填了就**以它为准**，落盘文件不再被读 |
| `MECHMIND_DB_PATH` | SQLite 路径，默认 `data/mechmind.db`（相对 `server/`） |
| `MECHMIND_UPLOAD_DIR` | 上传目录，默认 `data/uploads` |
| `MECHMIND_ADMIN_EMAIL` / `MECHMIND_ADMIN_PASSWORD` | 首次启动创建的管理员；口令留空时生成一次性随机密码并打印到日志 |
| `MECHMIND_EMBEDDING_ENABLED` | 本地向量检索开关，默认 `true`；`false` 退回纯词法检索（FTS5 + BM25Plus） |
| `MECHMIND_EMBEDDING_MODEL_DIR` | 模型目录，默认 `../models/granite-embedding-97m-multilingual-r2`（相对 `server/`） |
| `MECHMIND_LLM_BASE_URL` / `_API_KEY` / `_MODEL_*` | LLM 兜底配置；生产建议在管理端加密入库 |

无任何 LLM 配置时进入**降级模式**：页面全部可用，资源生成走知识库原文模板并标注。

## 6. 三维资产恢复

仓库只保存 `assets3d/models` 与 `assets3d/manifests`，资产元数据在数据库里。换库后可用
`python scripts/ops/import_assets.py --dry-run` 预演，`--apply` 按 `assets3d/seed.json` 幂等导入；
已存在同名资产会跳过，不覆盖教师后续修改。开发叠加 `compose.dev.yaml` 已把 `assets3d/` 只读挂进容器。

## 7. 词法与向量索引

### FTS5 词法索引

词法倒排持久化在 SQLite：`mm_chunk_search` 存 `tokenize(content)` 的空格连接结果与
`doc_len`，`mm_chunk_fts` 是 external-content FTS5，`mm_chunk_fts_vocab` 提供词表统计。
内容写入/更新/删除与索引行**同一事务**，由触发器同步 FTS5；启动时只建结构，不回填。

```bash
# 状态 / 对账（条数、缺失、孤儿、fts_orphan/fts_missing、stale、integrity-check）
docker compose run --rm api python scripts/ops/cli.py fts status
docker compose run --rm api python scripts/ops/cli.py fts check

# 全量重建（迁移未跑、索引损坏或手工改库后）
docker compose run --rm api python scripts/ops/cli.py fts rebuild

# 大量增删后合并 FTS 段
docker compose run --rm api python scripts/ops/cli.py fts optimize
```

生产库升级必须先跑结构迁移 v24（会建表并回填 21,523 条，实测约 16 秒）：

```bash
docker compose run --rm api python scripts/migrations/apply_light_migrations.py --status
docker compose run --rm api python scripts/migrations/apply_light_migrations.py
```

若启动日志出现 `FTS5 检索索引不完整`，说明迁移/回填还没跑；此时检索会返回空结果，
必须先执行迁移或 `fts rebuild`，不能带病上线。

回滚 v24（旧版本代码不依赖 FTS5，删表即可；先备份数据库）：

```sql
DROP TRIGGER IF EXISTS mm_chunk_search_ai;
DROP TRIGGER IF EXISTS mm_chunk_search_ad;
DROP TRIGGER IF EXISTS mm_chunk_search_au;
DROP TABLE IF EXISTS mm_chunk_fts_vocab;
DROP TABLE IF EXISTS mm_chunk_fts;
DROP TABLE IF EXISTS mm_chunk_search;
DELETE FROM mm_schema_migration WHERE version = 24;
```

回滚只影响词法索引；正文、知识点关联、向量表都不动。

### 向量索引

```bash
# 下载模型（约 118 MB，带 sha256 校验）；模型目录挂卷，下载会落到宿主 ./models
docker compose run --rm api python scripts/ops/cli.py model-fetch
docker compose run --rm api python scripts/ops/cli.py model-fetch --check

# 增量补建（按 content_hash 跳过未变内容）
docker compose run --rm api python scripts/ops/cli.py index-build --all

# 全量重建（语料大改或换模型后）
docker compose run --rm api python scripts/ops/cli.py index-build --all --rebuild

# 状态：FTS5 / 向量 / 是否与内容一致
docker compose run --rm api python scripts/ops/cli.py index-status
```

当前 21,523 条内容。本机实测空载约 20 块/秒，与 MinerU 等重任务并发时约 3 块/秒，
全量重建约 10–70 分钟。`mm_chunk_vector` 为空时检索退回纯词法检索，日志有
`向量检索不可用`。

### 运行参数（影响内存与 CPU）

| 参数 | 默认 | 说明 |
|---|---|---|
| `MECHMIND_EMBEDDING_THREADS` | 1 | 服务进程 ONNX 线程。单条查询用多线程更慢且空闲自旋，别调大；建索引用 `index-build --threads 8` |
| `OPENBLAS_NUM_THREADS` / `OMP_NUM_THREADS` | 1（镜像里已设） | 向量矩阵乘只有 21,523×384 量级，开满核全是同步开销 |

内存（2026-12-01 在 21,523 条生产库副本上实测，RSS/PSS/USS）：

| 场景 | RSS | PSS |
|---|---|---|
| 空闲 | 0.10 GB | 0.10 GB |
| 纯词法（FTS5 + BM25Plus 全库） | **0.084 GB** | 0.082 GB |
| + 全库向量矩阵（33 MB，一份） | 0.151 GB | 0.148 GB |
| + Granite ONNX 模型后完整混合检索 | **0.57 GB** | — |

FTS5 倒排约 **62 MB**（`dbstat`：data 61.6 MB + docsize/idx），`mm_chunk_search` 约
**136 MB**；两者与主库同文件，备份 `mechmind.db` 即包含。进程内只保留可见 chunk id
与查询词统计缓存（全局约 0.34 MB，5 个 scope 合计约 0.62 MB），向量矩阵全库只有一份
33 MB，scope 只存行索引。旧实现的全库 rank-bm25 约 2.0 GB、按课程各一份最高约 2.5 GB，
已移除；`mem_limit` 仍保留 3.5 GB 作为向量重建/异常余量，正常服务峰值约 0.6 GB。

阈值（`services/knowledge/evidence.py` 的 `THRESHOLDS`）在当前语料上标定，**语料显著变化后
必须重跑**。标定**只读数据库、只写一份校准 JSON**（不写向量表），但为了不误碰生产库，仍然
指向副本。副本和输出都要放在挂载目录里，容器才看得见：

```bash
cp server/data/mechmind.db server/data/mechmind_dev.db
docker compose run --rm api python scripts/ops/cli.py evidence-scan \
    --db data/mechmind_dev.db --out data/_CALIBRATION.json --scan
# 结果在宿主 server/data/_CALIBRATION.json；跑完删掉副本
rm server/data/mechmind_dev.db
```

容器内的 `/tmp` 和 `/app/data` 都不在挂载卷里，所以副本与输出一律写在 `server/data/` 下
（容器里是 `data/`）；`evidence-scan` 不依赖服务在跑。

## 8. 运维注意

- 知识内容只接受 Markdown / 纯文本：`POST /api/v1/mechmind/knowledge/chunks/upload`。
  **PDF 需离线转 Markdown 并清理页眉页脚与 OCR 噪声**，前后端都拒绝直接入库。正文按标题
  切块、按 `content_hash` 合并完全重复内容。只改正文不重建向量时，语义检索仍是旧向量
  （FTS5 词法索引即时生效）。
- 3D 资产只接受 GLB：先 `POST /api/media` 上传 GLB 拿到 `media_uuid`，再作为 `glb_path`
  建资产。**服务端不做 CAD 转换**，STEP/IGES/STL 需在建模软件里导出 GLB。
- 删除媒体前系统同时检查 `MediaFile` 与 `Asset3D` 引用，被引用返回 409；内容寻址下多条
  记录可能共享同一 `stored_path`，不要手工按路径删文件。
- **禁止再造单字 key 的全库替换脚本**：这类 key 会命中正常词内部，破坏范围不可控；清洗
  规则必须带上下文校验。
- 备份要覆盖：`server/data/mechmind.db`（用 `sqlite3 .backup`，不要直接 `cp` WAL 库）、
  `server/data/uploads/`，以及**实际生效的 JWT 密钥**（`.env` 里的 `MECHMIND_JWT_SECRET`
  或 `server/data/.jwt_secret`）。
- `env_file` 注入的变量在容器环境里是明文：`docker inspect` 与 `docker compose config` 都能
  看到 JWT 密钥和管理员口令。不要把这两条命令的输出贴到公开渠道；`server/.env` 保持 0600。

## 9. 目录约定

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
