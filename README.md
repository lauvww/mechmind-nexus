<div align="center">

# 机理智枢 · MechMind Nexus

**面向机械类专业的课程学习、知识检索与多智能体资源生成平台**

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Vue](https://img.shields.io/badge/Vue-3-42B883?logo=vue.js&logoColor=white)](https://vuejs.org/)
[![SQLite FTS5](https://img.shields.io/badge/SQLite-FTS5-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/fts5.html)
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

</div>

## 线上演示

https://102269.xyz

## 简介

机理智枢把机械类专业教材整理成可检索的规范知识内容，再围绕课程提供学习首页、章节学习、学习路径、练习测评、学习资源、三维模型演示与机械工程虚拟实验。

平台的核心约束是 **AI 不负责检索、不负责结构**：

- 检索由确定性的 **SQLite FTS5 磁盘倒排 + BM25Plus 精确重排**，以及本地 **Granite 向量**共同完成；
- 资源结构由代码生成，模型只负责填文字；
- 资源生成必须有知识库依据，无依据返回 `refused`，不落库；
- 学习助手不拒答：资料不足时由模型用通用知识回答，并声明来源性质。

## 功能

| 模块 | 能力 |
|---|---|
| 课程学习 | 13 门正式课程、165 个章级知识点、30,882 条有效知识内容 |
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
    A --> F[SQLite FTS5<br/>磁盘倒排]
    A --> V[Granite ONNX<br/>本地向量]
    A --> D[(SQLite<br/>课程 / 知识 / 业务)]
    A --> L[LLM Gateway<br/>OpenAI 兼容]
    F --> R[BM25Plus 精确重排]
    V --> H[两路融合]
    R --> H
    H --> E[Evidence 判定]
    E --> T[学习助手 / 资源生成 / 路径]
```

- **单容器、单进程**：FastAPI 托管前端静态文件，SQLite 存业务与索引，模型挂卷。
- **检索范围显式建模**：`GLOBAL_VISIBLE`（学习助手）/ `for_course`（课程资料）/ `for_points`（资源生成、路径）。
- **不引入** Redis、PostgreSQL、消息队列或外部向量数据库。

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

> 没有向量模型时平台仍可运行，检索自动退回 FTS5 纯词法；需要完整语义检索时再执行
> `docker compose run --rm api python scripts/ops/cli.py model-fetch`。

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
| `MECHMIND_EMBEDDING_ENABLED` | `true`；设为 `false` 退回纯词法检索 |
| `MECHMIND_EMBEDDING_THREADS` | `1`；服务进程 ONNX 线程，不建议调大 |
| `MECHMIND_LLM_*` | LLM 兜底配置；生产建议在管理端加密入库 |

## 数据与模型

| 目录 | 内容 | 是否进镜像 |
|---|---|---|
| `server/data/` | SQLite 数据库、上传文件、`.jwt_secret` | 否，必须挂卷 |
| `models/` | `granite-embedding-97m-multilingual-r2`（118 MB） | 否，必须挂卷 |
| `assets3d/` | GLB 模型与 manifest | 是 |
| `web/dist/` | 前端构建产物 | 是 |

数据库与模型属于数据，升级镜像不会覆盖；**备份时必须同时备份
`server/data/` 和实际生效的 JWT 密钥**。

## 索引运维

词法倒排在 SQLite 磁盘上，内容写入/更新/删除与索引行同事务同步。

```bash
# 状态 / 对账
docker compose run --rm api python scripts/ops/cli.py fts status
docker compose run --rm api python scripts/ops/cli.py fts check

# 全量重建 / 合并 FTS 段
docker compose run --rm api python scripts/ops/cli.py fts rebuild
docker compose run --rm api python scripts/ops/cli.py fts optimize

# 向量索引
docker compose run --rm api python scripts/ops/cli.py model-fetch
docker compose run --rm api python scripts/ops/cli.py index-build --all
docker compose run --rm api python scripts/ops/cli.py index-status
```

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
- 单进程部署；多 worker 会让 ONNX 模型与向量矩阵成倍占用内存，当前不启用。
- 资源生成依赖真实 LLM 配置；未配置时走原文模板降级，不会空白。

---

未附开源许可证。
