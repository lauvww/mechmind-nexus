<div align="center">

# 机理智枢 · MechMind Nexus

**面向机械类专业的课程学习、知识检索与多智能体资源生成平台**

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Vue](https://img.shields.io/badge/Vue-3-42B883?logo=vue.js&logoColor=white)](https://vuejs.org/)
[![Granite ONNX](https://img.shields.io/badge/Granite-ONNX%20384d-6B4FBB)](https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2)
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

</div>

## 线上演示

https://102269.xyz

## 简介

机理智枢把机械类专业教材整理成可检索的规范知识内容，再围绕课程提供学习首页、章节学习、学习路径、练习测评、学习资源、三维模型演示与机械工程虚拟实验。

平台的核心约束是 **AI 不负责检索、不负责结构**：

- 检索由 **Knowledge Engine 2.0** 确定性完成：本地 **Granite ONNX**（384 维、CLS pooling、L2 归一化）一次查询编码，并行召回**知识点级 / 知识单元级 / 语义片段级**三路语义向量，加权 RRF 融合后可选用本地 **Cross-Encoder ONNX** 精排；**没有 FTS5、BM25、关键词规则或远程 LLM 前置依赖**；
- 资源结构由代码生成，模型只负责填文字；
- **Evidence Engine** 独立完成证据 ID 校验、归属验证、父子片段恢复、去重、上下文整理与六状态判定（`SUFFICIENT / PARTIAL / INSUFFICIENT / CONFLICT / INPUT_INSUFFICIENT / UNCERTAIN`）；LLM 只做可选的语义证据评估，超时/不可用时返回 `UNCERTAIN`（不默认充分）；
- 资源生成必须有知识库依据，无依据返回 `refused`，不落库；
- 学习助手不拒答：资料不足时由模型用通用知识回答，并区分教材依据与通用知识。

## 功能

| 模块 | 能力 |
|---|---|
| 课程学习 | 13 门正式课程、165 个章级知识点、30,431 条有效知识内容 |
| 章节学习 | 章节目录、正文分段、公式与表格渲染、进度记录、上一章/下一章 |
| 学习助手 | 全库可见课程答疑，流式输出，后台静默更新六维学习画像 |
| 资源生成 | 讲义、思维导图、测验、拓展阅读、动画脚本，全部带引用 |
| 学习路径 | 按画像与掌握度排序，生成可执行的章节学习路径 |
| 练习测评 | 客观题判定、主观题评分、掌握度 EMA 更新 |
| 三维模型 | 28 个机械教学资产（含参数化曲柄滑块 primitive）：装配、爆炸、运动、剖切、基准面、零件树 |
| 虚拟实验中心 | 7 个内置实验（曲柄滑块、曲柄摇杆、双曲柄、平行四边形、行星齿轮、圆柱/锥齿轮、蜗轮蜗杆）：参数实时调节、浏览器端真实求解、完整周期曲线、预测→操作→观察→分析→提交、实验记录与自动评分、教师实验管理与教学任务 |
| 课程资料 | 课程内检索，命中片段直接渲染 Markdown 与公式 |

## 架构

```mermaid
flowchart LR
    B[Vue 3 浏览器] --> A[FastAPI 单容器]
    A --> G[Granite ONNX<br/>384维 CLS L2]
    G --> K[知识点级 Top-5]
    G --> U[知识单元级 Top-20]
    G --> S[语义片段级 Top-30]
    K --> F[加权 RRF 融合<br/>去重 / 父子片段合并]
    U --> F
    S --> F
    F --> R[本地 Cross-Encoder<br/>可选精排 / 失败降级]
    R --> E[Evidence Engine<br/>确定性证据包 + 可选 LLM 评估]
    E --> T[学习助手 / 资源生成 / 路径 / 课程资料检索]
    A --> D[(SQLite<br/>业务 + 三粒度向量)]
    A --> L[LLM Gateway<br/>OpenAI 兼容<br/>仅可选语义评估/生成]
```

- **单容器、单进程**：FastAPI 托管前端静态文件，SQLite 存业务与三粒度向量索引，模型挂卷。
- **检索范围显式建模**：`GLOBAL_VISIBLE`（学习助手）/ `for_course`（课程资料）/ `for_points`（资源生成、路径）；范围过滤在召回阶段按可见 id 生效。
- **不引入** Redis、PostgreSQL、消息队列、外部向量数据库、远程 Reranker API 或第二套 Embedding 模型。

## 快速开始

### 方式一：使用 Release 镜像

Release 页面提供可直接加载的 Docker 镜像：

```bash
# 私有仓库需要先 gh auth login
gh release download v1.0.0 \
  --repo lauvww/mechmind-nexus \
  --pattern 'mechmind-nexus-v1.0.0-image.tar.gz'
gh release download v1.0.0 \
  --repo lauvww/mechmind-nexus \
  --pattern 'SHA256SUMS'

sha256sum -c SHA256SUMS
docker load -i mechmind-nexus-v1.0.0-image.tar.gz
```

镜像只包含代码与依赖，**不包含数据库、上传文件和向量模型**。准备数据目录后启动：

```bash
git clone https://github.com/lauvww/mechmind-nexus.git
cd mechmind-nexus

cp server/.env.example server/.env
# 编辑 server/.env：至少设置管理员账号；JWT_SECRET 留空会自动生成

mkdir -p server/data models
sudo chown -R 10001:10001 server/data models

# 把已有的 mechmind.db / uploads / .jwt_secret 放进 server/data
# 把 granite-embedding-97m-multilingual-r2 放进 models/

docker compose up -d --no-build
```

访问 `http://127.0.0.1:8000`。

> 本地语义检索需要 Granite 向量模型与已构建的三粒度向量索引；模型缺失时检索返回空结果、
> Evidence 状态为 `UNCERTAIN`，不会退回关键词/词法算法。获取模型：
> `docker compose run --rm api python scripts/ops/cli.py model-fetch`；
> 可选精排模型：`docker compose run --rm api python scripts/ops/cli.py reranker-fetch`。

### 方式二：从源码构建

```bash
git clone https://github.com/lauvww/mechmind-nexus.git
cd mechmind-nexus

cp server/.env.example server/.env
mkdir -p server/data models
sudo chown -R 10001:10001 server/data models

docker compose up -d --build
```

首次启动会创建空数据库与管理员账号。管理员口令在 `server/.env` 的
`MECHMIND_ADMIN_PASSWORD`；留空时启动日志会打印一次性随机密码。

## 配置

配置集中在 `server/.env`（不提交）。常用项：

| 变量 | 默认 / 说明 |
|---|---|
| `MECHMIND_ADMIN_EMAIL` / `MECHMIND_ADMIN_PASSWORD` | 首次启动创建管理员；口令留空则生成一次性随机密码 |
| `MECHMIND_JWT_SECRET` | 留空时自动生成 `server/data/.jwt_secret`；同时用于派生 LLM Key 的加密密钥 |
| `MECHMIND_DB_PATH` | `data/mechmind.db`（相对 `server/`） |
| `MECHMIND_EMBEDDING_THREADS` | `1`；服务进程 Granite ONNX 线程，不建议调大 |
| `MECHMIND_EMBEDDING_MODEL_DIR` | `../models/granite-embedding-97m-multilingual-r2` |
| `MECHMIND_RERANKER_ENABLED` | `true`；设 `false` 关闭精排，退回多粒度融合排序 |
| `MECHMIND_RERANKER_MODEL_DIR` | `../models/reranker-mmarco-mMiniLMv2-L12-H384` |
| `MECHMIND_RERANKER_TOP_N` / `MECHMIND_RERANKER_BATCH_SIZE` | 精排输入 20 条 / 批大小 4（可配置） |
| `MECHMIND_RETRIEVAL_KP_TOP_K` / `UNIT_TOP_K` / `SEGMENT_TOP_K` | 5 / 20 / 30（三路召回参数可配置） |
| `MECHMIND_EVIDENCE_LLM_ENABLED` | `true`；设为 `false` 不调用 LLM 判证据（状态 `UNCERTAIN`） |
| `MECHMIND_LLM_*` | LLM 兜底配置；生产建议在管理端加密入库（基础检索不依赖） |

## 数据与模型

| 目录 | 内容 | 是否进镜像 |
|---|---|---|
| `server/data/` | SQLite 数据库、上传文件、`.jwt_secret` | 否，必须挂卷 |
| `models/` | `granite-embedding-97m-multilingual-r2`（约 118 MB）+ `reranker-mmarco-mMiniLMv2-L12-H384`（约 136 MB） | 否，必须挂卷 |
| `assets3d/` | GLB 模型与 manifest | 是 |
| `web/dist/` | 前端构建产物 | 是 |

数据库与模型属于数据，升级镜像不会覆盖；**备份时必须同时备份
`server/data/` 和实际生效的 JWT 密钥**。

## 索引运维（Knowledge Engine 2.0）

三粒度向量索引存 SQLite：
`mm_knowledge_point_vector`（知识点聚合语义向量）、`mm_chunk_vector`（知识单元级完整内容向量）、
`mm_semantic_segment`（语义片段 + 父子/上下文 + 向量）。每条向量记录模型、模型版本、维度、
编码配置版本、内容版本与索引版本；内容/关联/状态更新会把关联知识点、知识单元与语义片段标记
`stale`，检索只读取 `ready` 且内容版本匹配的向量，重建后恢复。

```bash
# 模型下载与校验（逐文件 sha256）
docker compose run --rm api python scripts/ops/cli.py model-fetch
docker compose run --rm api python scripts/ops/cli.py reranker-fetch

# 增量构建 / 全量重建三粒度索引（可中断续跑）
docker compose run --rm api python scripts/ops/cli.py index-build --all
docker compose run --rm api python scripts/ops/cli.py index-build --all --rebuild --threads 8
docker compose run --rm api python scripts/ops/cli.py index-build --course <course_uuid>

# 查看三粒度索引状态、内容版本、矩阵缓存
docker compose run --rm api python scripts/ops/cli.py index-status

# 自动化消融评估（从现有正文自动生成查询，非人工标注/非线上准确率）
docker compose run --rm api python scripts/ops/indexing/evaluate_engine.py --sample 100
```

旧 FTS5/BM25 索引与代码已删除（迁移 v29 删除 `mm_chunk_search` / `mm_chunk_fts` 与触发器，
保留全部业务数据）；结构迁移使用 `scripts/migrations/apply_light_migrations.py`（当前 v29）。

## 测试

```bash
# 后端
docker compose run --rm --no-deps api python -m pytest -q

# 前端类型检查与构建（含 vue-tsc）
docker compose build

# 前端单元测试（Vitest，含曲柄滑块几何/解析解一致性）
cd web && npm test
```

前端没有入库的 E2E 测试；浏览器验收使用真实 Chromium 手工脚本完成。

## 项目结构

```text
mechmind-nexus/
├── server/
│   ├── app/
│   │   ├── api/            # 路由：auth / courses / knowledge / learning / assistant / ...
│   │   ├── models/         # SQLModel 表模型
│   │   ├── services/       # 检索、LLM、Agent、知识库、三维资产、教学、虚拟实验
│   │   └── core/           # 配置、权限、SSE、时间
│   ├── tests/              # pytest
│   └── requirements.txt
├── web/                    # Vue 3 + TypeScript + Element Plus（experiments/ 为浏览器实验运行时）
├── assets3d/               # GLB 模型与 manifest
├── models/                 # 本地向量模型（挂卷，不进 Git）
├── scripts/
│   ├── ops/                # 索引、迁移、运维
│   └── migrations/         # 版本化结构迁移
├── Dockerfile
└── compose.yaml
```

## 已知边界

- 数据库与向量模型不在镜像里，Release 镜像需要配合数据卷使用。
- 教材入库只接受 Markdown / 纯文本；PDF 必须离线转 Markdown 并清理噪声。
- 三维资产只接受 GLB；STEP/IGES 请先在专业三维软件中导出 GLB，并保证一个刚体一个节点。参数化曲柄滑块由 `primitiveModel.ts` 按几何参数生成，不使用 GLB。
- 虚拟实验的 `motions` 传动实验是按声明转速缩放的运动关系演示，不做逐齿接触、摩擦、自锁或动力学仿真；几何参数化目前只对参数化曲柄滑块开放，GLB 四杆机构固定尺寸。
- 虚拟实验不执行教师填写的脚本：实验配置是严格白名单 JSON，仅允许数字参数、求解器绑定与输出源；`assembly` / `engineering_parameter` 类型接口已预留，内置实验以 `kinematics` / `transmission` 为主。
- 单进程部署；多 worker 会让 Granite、Cross-Encoder 模型与多粒度向量矩阵成倍占用内存，当前不启用。
- 资源生成依赖真实 LLM 配置；未配置时走知识库原文模板降级（`degraded=true`，`evidence_status` 记录真实状态，不伪造 `SUFFICIENT`），不会空白。
- Evidence 语义评估是可选增强；LLM 不可用/超时时只完成确定性证据整理，状态返回 `UNCERTAIN`，基础检索不受影响。
- 资源生成默认不额外调用 LLM 判证据（`MECHMIND_RESOURCE_EVIDENCE_LLM_ENABLED=false`），Evidence 状态未确认时仍按 `degraded` 模板输出并在内容中记录 `evidence_status`，不标记 `SUFFICIENT`。

---

未附开源许可证。
