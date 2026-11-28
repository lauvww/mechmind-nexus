# 机理智枢 —— 技术方案（README）

> 大模型驱动的机械职教多智能体学习平台 · 中国软件杯 A 组 A3 赛题参赛作品
> 本文档是项目技术方案的唯一真相源。**v6 · 2026-11-16 · 路线 C：自建精简单体（用户确认）**
> 比赛侧管理资料在 `D:\AQNU\学习类\竞赛\中国软件杯\8月大学生软件设计大赛\`，不在本仓库维护。

---

## 1. 项目一句话

面向机械职业教育的多智能体学习系统：对话构建学生画像 → 多智能体协作出**讲解文档、思维导图、题库、拓展阅读、交互式 3D 机构动画**五类个性化资源 → 动态规划学习路径 → AI 辅导伴学 → 练习评测闭环 → 教师审核把关。

对应 A3 官方 5 项功能（2026 届全文，存档于比赛侧 `docs/官方赛题/`）：画像 ≥6 维、多智能体资源生成 ≥5 类、学习路径与推送、智能辅导（加分）、学习效果评估（加分）；非功能性要求防幻觉与内容安全过滤、流式输出/进度追踪。

## 2. 技术栈（v6：自建精简单体）

> **决策背景**：LearnHouse 二开（v5 方案）实测后端 34.4 万行 Python / 前端 20.5 万行 TS / 81 张表 / 94 个页面 / 136 个前端依赖，本项目 P0 只需其中约 15%。用户 2026-11-16 决定**路线 C：彻底重写精简版**，只保留四块能力，前端全部自己写。

| 层 | 选型 | 说明 |
|---|---|---|
| 前端 | **Vue 3 + TypeScript + Element Plus + Vite** | 回到 v4 已定栈；表单/表格/课程页产出最快，AI 辅助开发效率最高 |
| 3D | **Three.js**（GLTFLoader）+ 自写装配查看器 | GLB 保留节点名与层级，热点/爆炸/运动脚本挂节点名 |
| 思维导图 | markmap | 资源类型之一，前端纯渲染 |
| 后端 | **FastAPI 单体（Python 3.12+）** | 一个服务装全部业务：认证、课程、知识库、五类 agent、3D 资源、管理端 |
| 数据校验/ORM | Pydantic v2 + **SQLModel** | 单文件 SQLite，`SQLAlchemy 2.0` 抽象 |
| 存储 | **SQLite 单文件** | 零外部依赖、提交即拷即走；数据库文件随项目走 |
| 认证 | JWT（PyJWT）+ bcrypt（passlib） | 三角色：学生 / 教师 / 管理员 |
| 检索 | **BM25（rank-bm25）+ 字符二元组分词** 与**本地向量**加权融合（0.4/0.6） | 离线可用；中文不引 jieba，用二元组切分 |
| 文档解析 | Markdown / 纯文本直读（PDF 需离线转换并清理） | 知识库上传 |
| 智能体 | **自建五类 agent**（画像/资源/路径/辅导/评测）+ **SSE 执行轨迹** | 固定顺序编排，每步 emit 事件，前端零模拟 |
| LLM 出口 | **统一 LLM Gateway**：多供应商（对话/视觉/向量三类模型，BaseURL/Key/启停/连通性测试），OpenAI 兼容协议；**无 Key 自动降级** | key 用 Fernet 加密存库，派生自 `.env` 的 JWT secret |
| 部署 | **无外部服务依赖**：`uvicorn` 单进程 + 前端静态构建产物由后端托管（或 `vite preview`） | 评委机器上 `pip install -r` + 一条命令启动 |
| 测试 | pytest（后端覆盖编排/检索/画像/评测/防幻觉/降级/接口）；开发期用 Playwright 做关键链路手工验收（不在仓库 CI） | A3 要交测试说明文档，测试即证据 |

**四条"不引入"边界**：

1. 不引入 Redis / Celery / 消息队列——单进程足够，SSE 直连
2. 不引入 PostgreSQL / 向量数据库——SQLite + BM25 与本地向量按 0.4/0.6 加权融合
3. 不引入 LangGraph / LangChain——五类 agent 顺序编排自写 200 行，比框架更好测、更好讲
4. 不训练任何模型、不自研检测算法——纯 API 调用

## 3. 系统架构

```text
┌──────────────────────────────────────────────────────────────┐
│ 前端 web/（Vue 3 + Element Plus + Three.js + markmap）          │
│  学生端：画像对话 / 课程学习 / 资源中心 / 3D 机构 / 路径 / 练习 │
│  教师端：资源审核 / 学情 / 知识库管理                            │
│  管理端：供应商与模型 / Prompt 版本 / 用量与成本 / 用户          │
└───────────────────────────┬──────────────────────────────────┘
                            │ REST + SSE（/api/*）
┌───────────────────────────▼──────────────────────────────────┐
│ 后端 server/（FastAPI 单体）                                    │
│  api/     auth · courses · knowledge · assistant · resources    │
│           paths · assess · assets3d · media · admin_llm · runs  │
│  services/                                                     │
│    knowledge/  入库 · BM25 · 向量 · 混合检索 · 证据 · 索引      │
│    agents/     五类 Agent + runtime（生命周期/trace）+ 校验      │
│    llm/        gateway · security（Key/SSRF）· async_bridge     │
│    assets3d/   converter（STEP/IGES/STL→GLB）· manifest·catalog │
│    resources/  payload（统一输出契约）                          │
│  core/    security（JWT/角色依赖）· deps · sse（含线程桥接）     │
└───────────────────────────┬──────────────────────────────────┘
                            │
                     SQLite（单文件）
                            │
                 LLM 供应商（OpenAI 兼容端点）
```

**四块保留能力（自建最小实现，不复用基座代码）**：

| 块 | 范围 | 为什么必须自己留 |
|---|---|---|
| 认证 | 注册/登录/会话/三角色/密码哈希 | A3 要求区分学生/教师/管理员 |
| 课程 | 课程 → 章级知识点 两级结构 + 专业方向 + 排序 + 发布状态 | 知识库与路径的载体 |
| 内容块 | 课程（可绑定知识点）下的 markdown 内容块（其余类型已移除，避免只存不渲染） | 生成产物要能给学生看 |
| 媒体 | 上传、存储、访问（本地目录） | 3D 模型、图片、附件 |

## 4. AI 的角色与边界

| AI 角色 | 职责 | A3 对应 |
|---|---|---|
| 画像抽取师 | 对话中抽取 6 维特征（知识基础/认知风格/学习节奏/学习目标/薄弱点/兴趣），每维带置信度 | ① 画像 ≥6 维 |
| 资源生成器 | 基于 RAG 候选与来源，生成讲解文档、导图结构、题库、拓展阅读 | ② 资源 ≥5 类 |
| 路径规划师 | 画像 + 掌握度 + 知识点依赖 → 有序学习路径并动态调整 | ③ 路径与推送 |
| AI 辅导员 | 多轮答疑，答案强制附库内引用；无依据拒答 | ④ 智能辅导 |
| 学习评测师 | 批改、掌握度更新（指数滑动平均）、薄弱点回流路径 | ⑤ 效果评估 |

**边界（防幻觉，A3 非功能性硬要求）**：

- 检索由 BM25 确定性完成，LLM 只拿候选与来源，**不负责检索**
- 资源结构由确定性代码生成，LLM 只填文字内容，**不负责结构**
- 无依据明确拒答（`refused: true` + 原因），证据冲突降置信并提示人工复核
- 3D 渲染由 Three.js 确定性完成
- 所有生成内容必带 `citations`（来源 id + 摘录）
- **不训练任何模型**，纯 API 调用

**角色二：AI 作为开发助手（开发方式）**——本项目由用户以 AI 助手辅助开发；所用 AI Coding 工具按 A3 官方提交要求说明。

## 5. 目录结构

```text
mechmind-nexus/
├── server/                      # FastAPI 单体（本项目自建）
│   ├── app/
│   │   ├── main.py              # 应用入口、路由挂载、静态托管
│   │   ├── config.py            # 环境变量与路径配置
│   │   ├── db.py                # SQLModel engine / session / init
│   │   ├── models/              # users, courses, knowledge, profile,
│   │   │                        # resources, paths, quizzes, assets3d, llm, runs
│   │   ├── api/                 # auth, courses, knowledge, assistant, resources,
│   │   │                        # paths, assess, assets3d, media, admin_llm, runs
│   │   ├── services/
│   │   │   ├── knowledge/       # ingestion, retrieval, hybrid, evidence,
│   │   │   │                    # embedding, vector_index, scope
│   │   │   ├── agents/          # tutor / profile / resource / path / assess,
│   │   │   │                    # runtime（生命周期/trace）, validators
│   │   │   ├── llm/             # gateway, security（Key 加密 + SSRF）, async_bridge
│   │   │   ├── assets3d/        # converter, manifest, catalog
│   │   │   └── resources/       # payload
│   │   └── core/                # security（JWT/角色）、deps、sse
│   ├── data/                    # SQLite 文件与上传目录（git 忽略）
│   ├── tests/                   # pytest + fixtures/ + assets3d/ 验收脚本
│   └── requirements.txt
├── web/                         # Vue 3 + Element Plus + Vite
│   └── src/{api,views,router,stores,components,three,styles}
├── assets3d/                    # 内置 3D 库（GLB + manifest 规范）
├── scripts/                     # dev 不入库；ops/migrations 入库
│   ├── dev/{corpus,assets3d,utils}/
│   ├── ops/{cli.py,checks,database,embedding,indexing}/
│   └── migrations/              # 版本化结构迁移
└── docx/                        # 技术方案与状态文档
```

命名规范：Python 蛇形 + 类型注解，中文 docstring；TS camelCase / 组件 PascalCase；GLB 与节点名蛇形语义名（热点/运动挂节点名，禁索引号）。

## 6. 功能模块（P0=初赛必需，P1=有余量做）

P0（18 项）：账户三角色 / 课程知识库 / 多智能体编排（SSE 轨迹）/ 对话式画像 / 讲解文档 / 思维导图 / 练习题 / 拓展阅读 / 交互式 3D 动画 / 学习路径与推送 / AI 辅导 / 练习与效果评估 / 教师端 / 管理端 / 防幻觉与内容安全 / 降级模式 / 生成进度追踪 / 测试套件。

P1（4 项）：模型上传（GLB）/ 第二门课程 / 学习行为看板 / 操作审计日志。

后续扩展（暂不排期）：短视频讲解合成、上传 STEP 的浏览器解析（occt-import-js）、移动端适配。

## 7. 三维资产方案

- **GLB 终态**：CAD（STEP/IGES/STL）→ 服务端 `services/assets3d/converter.py`（OCP + trimesh）→ GLB；`scripts/ops/` 只是批量入口。
  保留装配层级、零件节点名与材质；热点、爆炸、运动全挂节点名。转换与后端共用项目根 `.venv`。
- **参数化图元**：机构可用 `primitive` JSON 直接生成几何（box / cylinder / tube / channel / screw /
  bearing / profile / assembly），无 GLB，体积从 MB 级降到 KB 级；齿廓用渐开线点集。
- **查看器**：`web/src/three/assemblyViewer.ts`（内核）+ `Asset3DViewer.vue`（外壳）。
  零件清单扁平为顶层单位；爆炸 radial/axis/custom；声明式 `motions` 与约束图 `kinematics`
  两条运动通路；逐件装配演示；视角预设；统一钢灰金属材质；点选只高亮该零件。
- **manifest**：`<中文模型名>.json`，只保留运行时字段（`dimensions_mm` / `nodes` / `motions` /
  `explode` / `assembly_steps` / `primitive` / `kinematics`）。归一化系数由
  `1 / max(dimensions_mm)` 计算（参数化图元由构建结果给出），manifest 不记来源与许可。
- **动起来的原则**：有真实传动比才写 rpm；没有就留空。四杆/滑块用约束图逐帧解几何约束，
  不是给每个零件拍一个转速。齿轮只按传动比转，不逐齿模拟啮合。
- **已知边界**：空间机构（锥齿轮）不进平面求解器；归一化显示（真实比例模式已移除）。

## 8. 数据与知识库方案

- A3 官方硬性测试数据：自建一门完整课程知识库（用户主笔）。
- 结构与合规：课程按真实教材章结构建章级知识点，来源与授权登记见 `docx/知识库与RAG语料.md`。
- 检索链路：上传（MD/TXT）→ 按标题分块 → 哈希去重 → BM25 ∪ Granite 向量融合 → 依据判定。
  当前 12 门课 / 155 个章级知识点 / 12,800 条规范知识内容；PDF 前后端均不接受直接入库，
  须离线转 Markdown。来源与许可、已知限制见 `docx/知识库与RAG语料.md`。

## 9. 工程规范

- **开源与素材合规**：不复制第三方项目代码（LearnHouse 仅作产品形态参考，不作代码来源，故不承担 AGPL 义务）；`docx/` 保留「参考资料与致谢」章节，写明 LearnHouse / gen-mentor / kotaemon 的设计借鉴点与链接。3D 模型与知识库素材来源在提交文档标注许可。
- **密钥**：只走 `.env` / 环境变量；文档、脚本、日志、git 禁写密钥；供应商 key 入库前 Fernet 加密。
- **降级（P0 硬出口）**：无 API Key 时 BM25 + 模板资源（标注"由课程原文整理"），全流程可演；演示视频录有 Key / 无 Key 双版本。
- **测试**：pytest 覆盖编排/画像/检索/评测/防幻觉/降级/权限隔离/接口；关键链路 Playwright smoke。
- **提交物**（初赛）：PPT + 源码 + 可运行文件 + ≤7 分钟视频 + 文档（开发说明/测试说明）+ AI Coding 工具说明。

## 10. 当前状态

- 后端：FastAPI + SQLModel + SQLite，认证/课程/知识库/五类 agent/评测/3D 资源/管理端全部可跑；
  `pytest` **251 passed**（Services 分组重构后）。
- 前端：Vue 3 + TypeScript，`vue-tsc --noUnusedLocals --noUnusedParameters` 零错误，`vite build` 通过。
- 知识库：12 门课程 / 155 个章级知识点 / 12,663 条规范知识内容 / 14,188 条知识点关联；
  内容与知识点多对多，BM25 ∪ 向量融合检索，向量索引按需重建。
- 3D 资源：6 个机构资产（5 个 GLB + 1 个参数化图元），全部在真实 Chromium 中验收。
- 详细决策见 `docx/DECISIONS.md`，部署见 `docx/DEPLOY.md`。

## 11. 参考与致谢

- **LearnHouse**（AGPL-3.0，learnhouse/learnhouse）：产品形态与模块划分参考（课程-章节-活动、三角色、功能开关式设计）。**未复制其代码**。
- **gen-mentor**（CC0-1.0，GeminiLight/gen-mentor，WWW'25 Oral）：五类 agent 的端点契约与职责划分参考。
- **kotaemon**（Apache-2.0，Cinnamon/kotaemon）：RAG 分块与引用呈现参考。
- 官方赛题全文（A3）：比赛侧 `D:\AQNU\...\8月大学生软件设计大赛\备赛工作\docs\官方赛题\`
- 参考实现存档（EduAgent-Studio）：比赛侧 `...\备赛工作\docs\参考仓库\`
