# PROJECT.md — 项目总览

## 背景

机理智枢是中国软件杯 A 组 A3「基于大模型的个性化资源生成与学习多智能体系统开发」赛题的
参赛作品。以 AI 助手辅助开发的方式完成，工程实现与决策记录都在本仓库。

## 目标

2027 年 7 月中下旬提交初赛作品（源码 + 可运行文件 + 文档 + ≤7 分钟视频）；若晋级，8 月
现场答辩与系统演示。

## 范围

做什么：

- 机械职教场景的学习多智能体系统（画像 / 资源 / 路径 / 辅导 / 评测五类 Agent）
- 个性化课程学习中心：课程学习首页、章节学习工作区、章节进度与学习建议
- 交互式 3D 机构动画作为「多模态教学资源」的差异点
- 多供应商 LLM Gateway + FTS5/BM25Plus/向量检索 + 证据分层防幻觉 + 无 Key 降级

不做什么：

- 不训练模型、不自研算法、不碰硬件
- 不复用 3D 大赛作品资产与国一算法成果（一稿多投红线）

## 技术栈

- 语言：Python 3.12+ / TypeScript
- 架构：FastAPI 单体 + Vue 3 前端 + SQLite；无 Redis / PostgreSQL / Celery，部署为单容器
- 后端：FastAPI + SQLModel，`server/`
- 前端：Vue 3 + Element Plus + Vite + Three.js，`web/`
- 智能体：自建五类 Agent + 顺序编排 + SSE 轨迹；不引入 LangGraph / LangChain
- 检索：SQLite FTS5（字符二元组）+ BM25Plus 精确重排 ∪ 本地 Granite 向量，多信号依据判定
- LLM：统一 Gateway，多供应商 OpenAI 兼容端点，Fernet 加密存库，无 Key 自动降级
- 运行：`docker compose up -d --build`（:8000）；开发用 `compose.dev.yaml` 叠加；生产托管 `web/dist`

## 关键路径

- 源码：`server/`、`web/`；资源：`assets3d/`、`models/`
- 配置：`server/.env`（不提交）；LLM 供应商可经管理端加密入库
- 文档：`docx/`（`README.md` 为技术方案唯一真相源）
- 测试：`server/tests/`（pytest）
- 3D 资产：只接受 GLB（STEP/IGES 在三维建模软件里离线导出），服务端无 CAD 内核
- 知识库：`server/data/mechmind.db`，正文不带书名 / 作者 / 路径

## 验证方式

- 构建：`docker compose up -d --build`（镜像内跑 vue-tsc + vite build）
- 测试：`docker compose run --rm --no-deps api python -m pytest -q` + 关键链路真实 Chromium 验收
- 运行：`docker compose up -d --build` / `docker compose down`；降级模式（无 Key）全流程可演

## 安全规则

- 不在文档中记录密钥、token、cookie、password、secret 或账号凭证；只走 `.env` / 环境变量。
- 删除、覆盖、发布、部署上线前必须先确认。

## 课程范围

13 门课程，三个方向：

- **机械基础与设计**：机械制图、工程力学（理论力学 + 材料力学）、机械原理、机械设计、
  机械控制工程、液压与气动
- **机械制造与材料成型**：机械制造技术、材料科学基础、材料成型技术、冲压成形与模具设计、
  注射成型工艺与材料应用
- **汽车工程**：汽车构造、汽车理论

知识库规模、分块与检索策略见 `docx/知识库与RAG语料.md`。机械原理、机械设计没有新教材，
正文来自旧库去重叠后重切；机械设计手册第 1–7 卷作为辅助资料入库，液压与气动是正式课程。

报名与团队信息在比赛侧资料中维护，不写入本仓库。