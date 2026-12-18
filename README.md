<div align="center">

# 机理智枢 · MechMind Nexus

**面向机械类专业的一体化课程学习、知识检索与虚拟实验平台**

[![Rust](https://img.shields.io/badge/Rust-Axum%20%2B%20SQLx-000000?logo=rust&logoColor=white)](https://www.rust-lang.org/)
[![Vue](https://img.shields.io/badge/Vue-3-42B883?logo=vue.js&logoColor=white)](https://vuejs.org/)
[![SQLite](https://img.shields.io/badge/SQLite-3-003B57?logo=sqlite&logoColor=white)](https://sqlite.org/)
[![ONNX](https://img.shields.io/badge/Granite-ONNX%20384d-6B4FBB)](https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2)
[![Linux](https://img.shields.io/badge/Linux-native%20%2B%20systemd-1793D1?logo=linux&logoColor=white)](https://www.kernel.org/)

[在线体验](https://102269.xyz) · [功能](#功能) · [快速开始](#快速开始) · [部署](#部署) · [项目结构](#项目结构)

</div>

## 简介

机理智枢把机械类专业教材整理成可检索的规范知识内容，再围绕课程提供学习首页、章节学习、学习路径、练习测评、学习资源、学习助手，以及三维教学中心（模型探索、虚拟实验、实验记录与教师管理）。

平台采用**单进程原生部署**：Rust 后端同时提供 API 与前端静态文件，SQLite 保存业务数据与三粒度向量索引，进程内加载 Granite 向量模型和可选 Cross-Encoder，不依赖 Docker、Python、Node.js 或外部向量数据库。

核心约束是 **AI 不负责检索、不负责结构**：

- 检索由本地语义向量确定性完成，三路召回后用加权 RRF 融合，可选 Cross-Encoder 精排；
- 资源结构由代码生成，模型只负责填写内容；
- Evidence Engine 独立完成证据校验、归属验证、去重、上下文整理与六状态判定；
- 资源生成必须有知识库依据，无依据返回 `refused`，不落库。

## 功能

| 模块 | 能力 |
|---|---|
| 课程学习 | 13 门课程、165 个章级知识点、30,431 条有效知识内容 |
| 章节学习 | 章节目录、正文分段、公式与表格渲染、学习进度、上一章/下一章 |
| 学习助手 | 全库课程答疑、流式输出、思考过程折叠、可点击引用（只来自本次返回引文）、后台更新六维学习画像 |
| 学习资源 | 讲义、思维导图、测验、拓展阅读、动画脚本，全部带引用 |
| 学习路径 | 按画像与掌握度排序，生成可执行的章节学习路径 |
| 练习测评 | 客观题判定、主观题评分、掌握度 EMA 更新、错题本 |
| 教学工作台 | 学期、行政班、教学班、教学任务、作业/实验提交、批改与班级分析 |
| 三维教学中心 | 模型探索（27 个机械教学资产：装配、爆炸、运动、剖切、基准面、零件树、教学观察）、虚拟实验目录、我的实验记录，以及教师模型/实验管理 |
| 界面系统 | 统一 `--mm-*` 语义设计变量、四类布局（学习/工程工作区/教学管理/系统管理）、统一上下文往返与 ECharts 图表层 |
| 虚拟实验 | 7 个内置实验：参数实时调节、浏览器端真实求解、完整周期曲线、预测→操作→观察→分析→提交、自动评分 |
| 课程资料 | 课程内检索，命中片段直接渲染 Markdown 与公式 |

## 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Rust、Axum、Tokio、SQLx、SQLite、ort |
| 前端 | Vue 3、TypeScript、Vite、Element Plus、Three.js、Pinia、ECharts |
| 检索 | Granite Embedding 97M Multilingual R2（384 维 ONNX）、加权 RRF、可选 Cross-Encoder |
| 部署 | Linux 原生二进制、systemd、ONNX Runtime 1.31.0 |

## 系统架构

```mermaid
flowchart LR
    U[Vue 3 浏览器] --> A[Rust Axum 单进程]
    A --> G[Granite ONNX<br/>384 维语义编码]
    G --> K[知识点级召回]
    G --> C[知识单元级召回]
    G --> S[语义片段级召回]
    K --> F[加权 RRF 融合]
    C --> F
    S --> F
    F --> R[可选 Cross-Encoder 精排]
    R --> E[Evidence Engine<br/>证据包 + 六状态]
    E --> T[学习助手 / 资源生成 / 学习路径]
    A --> D[(SQLite<br/>业务 + 三粒度向量)]
    A --> L[LLM Gateway<br/>可选语义评估与生成]
```

- 检索范围在召回阶段确定：全库、单课程、指定知识点。
- 精排超时或失败自动退回融合排序，不影响基础检索。
- 模型推理在受控 worker 线程执行，有界队列，不阻塞请求线程。
- LLM 只做可选的语义评估与内容生成，不作为检索的前置条件。

## 快速开始

### 环境要求

- Linux x86_64
- Rust 工具链（构建源码时）
- Node.js 20+（构建前端时）
- ONNX Runtime 1.31.0（运行时动态库）
- Granite 向量模型；可选 Cross-Encoder 精排模型
- `assets3d/models` 下的 GLB 三维模型（体积较大，不随 Git 仓库发布）

模型文件较大，不放入 Git 仓库，需要放到 `models/`：

```text
models/
├── granite-embedding-97m-multilingual-r2/
│   ├── model_quint8.onnx
│   ├── tokenizer.json
│   └── config.json
└── reranker-mmarco-mMiniLMv2-L12-H384/
    ├── model_quint8_avx2.onnx
    ├── tokenizer.json
    └── ...
```

### 本地运行

```bash
git clone https://github.com/lauvww/mechmind-nexus.git
cd mechmind-nexus

cp .env.example .env
# 编辑 .env：至少填写 MECHMIND_JWT_SECRET、MECHMIND_ADMIN_EMAIL、MECHMIND_ADMIN_USERNAME、MECHMIND_ADMIN_PASSWORD

cargo build --release

# 构建前端
cd web && npm ci && npm run build && cd ..

# 初始化数据库、管理员、三维资产
./target/release/mechmind-backend db-init
./target/release/mechmind-backend admin-init
./target/release/mechmind-backend assets-import

# 构建三粒度索引（首次较慢）
./target/release/mechmind-backend index-build

# 启动（ONNX Runtime 路径写在 .env 的 MECHMIND_ORT_LIB）
./target/release/mechmind-backend serve
```

访问 `http://127.0.0.1:8000`。账号可用 `./target/release/mechmind-backend user-create <email> <username> <password> [teacher|student|admin]` 创建；`admin-init` 用于初始化首个管理员。

## 部署

本地开发统一用 `scripts/mechmind.sh`：

```bash
scripts/mechmind.sh build            # 构建前端与 debug 二进制
scripts/mechmind.sh build --release  # 构建前端与 release 二进制
scripts/mechmind.sh start            # 后台启动，PID 与日志在 .run/
scripts/mechmind.sh status
scripts/mechmind.sh logs
scripts/mechmind.sh stop
scripts/mechmind.sh restart --build
```

生产环境使用 Linux 原生运行包 + systemd：

```bash
# 在构建机准备 ONNX Runtime 1.31.0 后打包
scripts/mechmind.sh release --version 0.1.0 \
  --onnxruntime-dir /path/to/onnxruntime-linux-x64-1.31.0/lib

# 把 dist/*.tar.gz 与 .sha256 上传到服务器，解压后安装
tar -xzf mechmind-nexus-0.1.0-x86_64-unknown-linux-gnu.tar.gz
sudo scripts/mechmind.sh install mechmind-nexus /opt/mechmind-nexus
sudo nano /etc/mechmind/mechmind.env   # 必填 MECHMIND_JWT_SECRET（模板占位值会被拒绝）
sudo systemctl start mechmind-backend
```

安装脚本只替换代码与配置资产，**不会覆盖 `data/`、`models/` 与 `data/uploads/glb` 中用户上传的 GLB**；升级时保留数据库、上传文件和模型。内置 GLB 位于 `assets3d/models`，用户上传的 GLB 位于 `data/uploads/glb`（两者以同一 `glb_path` 相对路径引用）。

数据库、上传目录、模型目录、前端产物、ONNX Runtime 路径与全部 `MECHMIND_*` 配置都只放在环境文件（`.env` / `/etc/mechmind/mechmind.env`）中；systemd 单元只有 `EnvironmentFile=` 指向该文件，不再写任何 `Environment=`。服务默认只监听回环地址，由 Nginx/Caddy 终止 TLS。

## 项目结构

```text
mechmind-nexus/
├── src/                 # Rust 后端
│   ├── auth/            # 账号、JWT、角色与权限
│   ├── courses/         # 课程、知识点、课程编辑权限
│   ├── knowledge/       # 知识内容、语义编码、三粒度索引、检索与 Evidence
│   ├── learning/        # 学习进度、画像、路径、测评、错题本、学习助手
│   ├── resources/       # 资源生成、结构校验、教师审核
│   ├── teaching/        # 学期、教学班、教学任务、提交与批改
│   ├── assets/          # 三维资产、manifest、教学关联
│   ├── experiments/     # 内置实验、配置校验、实验记录与评分
│   ├── files/           # 上传、下载、附件权限
│   └── infra/           # LLM Gateway、SSE、运行记录
├── web/                 # Vue 3 前端
│   ├── src/styles/      # tokens.css 语义变量与 Element Plus 主题同步
│   ├── src/layouts/     # 学习布局、阅读布局、工程工作区布局、管理布局
│   ├── src/components/  # UI 基础件、ECharts 封装、三维查看器、教学资源组件
│   ├── src/utils/       # navigationContext、routeAccess、revisionSave、assistantText 等
│   └── src/views/       # 学习、studio（三维教学）、teach（教学/资源管理）、system（系统管理）
├── assets3d/
│   ├── models/          # GLB 三维模型
│   ├── manifests/       # 每个模型一份 manifest
│   ├── experiments/     # 7 个内置实验定义
│   └── seed.json        # 资产导入种子
├── models/              # 本地推理模型（不提交）
├── scripts/mechmind.sh  # 统一脚本：构建 / 打包 / 安装 / 本地启停 / systemd 单元 / 环境模板
├── data/                # schema.sql；本地数据库与上传目录不提交
├── Cargo.toml
└── README.md
```

## 前端路由与界面体系

前端采用克制的工业软件风格：所有页面只使用 `web/src/styles/tokens.css` 的 `--mm-*` 语义变量，Element Plus 通过 `element-theme.css` 同步主题。页面按职责归入四个一级导航组：

| 路由组 | 页面 | 说明 |
|---|---|---|
| `/learn/*` | 课程目录、课程学习、章节阅读、学习资源、学习路径、练习测评、学习助手、我的任务、错题本 | 学生学习工作区；阅读布局在宽屏显示目录 + 正文 + 助教三列，1024–1279px 先收起目录，窄屏改抽屉；学情画像按需打开，不常驻挤压正文 |
| `/studio/*` | `/studio/models`、`/studio/models/:assetId`、`/studio/experiments`、`/studio/experiments/:experimentId/run`、`/studio/history` | 三维教学中心：模型探索、虚拟实验目录、独立实验工作区与我的实验记录。模型列表只取摘要，打开模型才加载完整 Manifest、教学关联与相关实验；实验工作区采用左参数、中画布与播放条、底部曲线停靠区、右实验记录 |
| `/teach/*` | 教学工作台、教学班（`tab=overview/students/tasks/grading/analytics/teachers`）、教学任务、批改评分、课程维护/资料、模型管理/编辑、实验管理/编辑 | 教师与管理员；模型编辑和实验配置使用独立路由页面（`/teach/models/new`、`/teach/models/:assetId/edit`、`/teach/experiments/new`、`/teach/experiments/:experimentId/edit`），不在大弹窗中编辑；学生不显示入口且路由守卫与后端权限双重拦截 |
| `/system/*` | 行政班与学期、系统设置、运行记录 | 仅管理员；管理 LLM 供应商（密钥只存环境变量引用）、用量、角色与运行记录 |

登录后学生默认进入 `/learn/courses`，教师/管理员进入 `/teach`；旧路由 `/courses`、`/teaching-center/*`、`/teaching/*`、`/my-tasks`、`/admin`、`/runs` 等不保留别名或重定向，统一由 404 页面处理。前端 History 模式下后端对页面路径回退到 `web/dist/index.html`，缺失的 JS/CSS/字体等静态资源返回真实 404，不会被误当成 HTML。

### 三维教学中心

- **模型探索** `/studio/models` 与 `/studio/models/:assetId`：左侧停靠模型目录/分类搜索/零件页签，中间深色三维画布，右侧展示结构摘要、运动与装配说明、教学观察重点（支持高亮/清除/恢复）、相关章节与虚拟实验；切换模型会清理旧三维对象。
- **虚拟实验目录** `/studio/experiments`：按课程/知识点/类型/难度/关键词筛选已发布实验并保留返回上下文；每张卡片展示关联模型，可查看模型或进入实验。
- **实验运行工作区** `/studio/experiments/:experimentId/run`：参数实时调节与需要显式/防抖应用的几何尺寸分离，显示当前输入与上一组已应用几何的差异；几何非法时保留上一个有效模型与对应曲线；曲线停靠区可收合、调高，真实采样点可点击定位输入转角；实验记录保存按修订队列串行化，旧请求完成不会覆盖较新状态；存在未保存修改时离开会提示保存并离开或留在当前页；教师预览不创建学生记录。
- **我的实验** `/studio/history`：进行中、已提交与历史记录，查看评分、教师最终成绩、参数快照、观察记录与结果曲线。
- **章节联动**：章节页三维教学资源卡片与相关实验进入新路由并保留 `from=chapter&courseUuid=...&kpId=...`，返回时恢复原章节与阅读滚动位置；模型↔实验、实验目录↔模型同样通过统一上下文返回。

### 数据关系与后端接口

- 模型与实验保持独立业务表与权限：`knowledge_points` 通过 `asset_teaching_links` 关联 `assets`（GLB + Manifest），通过 `experiment_knowledge_points` 关联 `experiments`，每个实验通过 `experiments.asset_id` 复用已有模型资产。
- 前端重写不新增或修改业务接口；仅沿用现有 `GET /assets3d?summary=true`（模型摘要）、`GET /assets3d/{asset_id}`、`GET /assets3d/{asset_id}/teaching-links` 与 `GET /experiments/catalog?asset_id=` 等能力，模型列表不会请求完整 Manifest。
- 模型访问由 `asset_visible_to()` 校验，实验访问由 `experiment_consumable()` 校验；前端隐藏入口和路由守卫不能替代后端授权。

## 配置

所有环境变量只在 `.env.example` 中维护（本地 `.env` 从它复制；生产环境文件 `/etc/mechmind/mechmind.env` 由 `scripts/mechmind.sh env` 生成，变量与 `.env.example` 一致）。说明见文件内注释。

```bash
# 本地
cp .env.example .env

# 生产（安装脚本首次安装时也会生成）
scripts/mechmind.sh env > /tmp/mechmind.env
```

## 三维资产与虚拟实验

- 三维资产只接受 GLB，服务端不做 CAD 转换；GLB 文件体积较大，不随 Git 仓库发布，克隆后需放入 `assets3d/models/` 或使用发布包。教师上传的 GLB 写入 `data/uploads/glb`（持久化数据目录），不随版本替换；下载接口按资产可见性鉴权。
- 每个模型配一份 `assets3d/manifests/<模型名>.json`，描述节点、运动、爆炸、装配步骤、约束图与可调几何。
- 参数化图元（曲柄滑块、平行四边形）由前端按几何参数生成；四杆 GLB 支持按杆长沿轴向缩放并重新对齐铰点，约束图与曲线同步更新。
- 齿轮系的齿形已烘焙在 GLB 中，不提供齿数/模数的假参数。
- 内置实验定义独立放在 `assets3d/experiments/*.json`，与模型 manifest 分开管理。

## 已知边界

- 数据库使用 Rust 后端独立 schema（`data/schema.sql`），接口与令牌由当前后端统一管理；账号可用 `mechmind-backend user-create <email> <username> <password> [teacher|student|admin]` 创建或更新，登录校验兼容已导入账号的 bcrypt 哈希，新写入密码使用 Argon2id。
- 服务为单进程；模型每个进程加载一份，不建议多 worker 重复加载。
- 数据库为 SQLite，适合单机部署与中小规模并发。
- 三维资产与虚拟实验的几何求解在浏览器端完成，服务端不逐帧仿真、不执行用户脚本。
- 资源生成必须有课程依据；模型或结构失败不落库，不提供模板兜底。

## License

本项目暂未添加开源许可证。
