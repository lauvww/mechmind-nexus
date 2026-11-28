# PROJECT.md — 项目总览

## 背景

机理智枢是中国软件杯 A 组 A3 赛题（基于大模型的个性化资源生成与学习多智能体系统开发）的参赛作品。用户（安庆师范大学机械专业研二）以"AI 助手辅助开发 + 成熟开源栈"方式在约 4 周内完成主体，参赛取向为不花太多时间、不练实操技能、好拿奖。

## 目标

2027 年 7 月中下旬提交初赛作品（源码 + 可运行文件 + 文档 + ≤7 分钟视频）；若晋级，8 月现场答辩 + 系统演示。

## 范围

做什么：

- 机械职教场景的学习多智能体系统（画像/资源生成/路径/辅导/评测五类 agent）
- 交互式 3D 机构动画作为"多模态教学视频/动画"资源类型（差异点）
- 多供应商 LLM Gateway + BM25 RAG + 证据分层防幻觉 + 无 Key 降级

不做什么：

- 不训练模型、不自研算法、不碰硬件
- 不做 A1 类国产化生态绑定（该路线已放弃）
- 不复用 3D 大赛作品资产与国一算法成果（一稿多投红线）

## 技术栈

- 语言：Python 3.12+ / TypeScript
- 架构：**自建精简单体（路线 C）**——FastAPI 单体 + Vue 3 前端 + SQLite；无 Redis / PostgreSQL / Celery / Docker 依赖
- 框架：FastAPI（`server/`）+ Vue 3 + Element Plus + Vite（`web/`）+ Three.js（3D 模块）
- 智能体：自建五类 agent（画像/资源/路径/辅导/评测）+ 顺序编排器 + SSE 执行轨迹；不引入 LangGraph/LangChain
- 检索：BM25（rank-bm25）+ 字符二元组分词 ∪ 本地向量检索，多信号依据判定
- LLM：统一 Gateway，多供应商 OpenAI 兼容端点，Fernet 加密存库，无 Key 自动降级
- 包管理：pip（requirements.txt）/ npm（package.json）
- 运行方式：`uvicorn app.main:app`（:8000）；开发时 `npm run dev`（:5173，代理 /api）；生产由后端托管 `web/dist`

## 关键路径

- 源码：`server/`（FastAPI）、`web/`（Vue3）；本项目新增 `assets3d/`、`scripts/`
- 配置：`server/.env`（不提交）；LLM 供应商可经管理端加密入库
- 文档：`docx/`（技术方案 `docx/README.md` 为唯一真相源）
- 测试：`server/tests/`（pytest）
- 3D 资产：`assets3d/`（GLB + manifest）；转换能力在 `server/app/services/assets3d/converter.py`，批量入口 `scripts/ops/step_to_glb.py`
- 知识库：SQLite（`server/data/mechmind.db`），正文不带书名/作者/路径
- 无二开基座遗留（`base/` 已删除）

## 验证方式

- 构建：`cd web && npm ci && npm run build`；`cd server && ../.venv/bin/python -m pytest -q`
- 测试：pytest 全覆盖 + 关键链路真实 Chromium 验收
- 本地运行：`bash scripts/ops/restart_api.sh`（单端口 8000，FastAPI 托管 dist）；降级模式（无 Key）全流程可演

## 安全规则

- 不在文档中记录密钥、token、cookie、password、secret 或账号凭证；只走 `.env`/环境变量。
- 删除、覆盖、发布、部署上线前必须先确认。

## 课程范围

已建 12 门课程，分三个方向：

- **机械基础与设计**：机械制图、工程力学（理论力学 + 材料力学）、机械原理、机械设计、机械控制工程
- **机械制造与材料成型**：机械制造技术、材料科学基础、材料成型技术、冲压成形与模具设计、注射成型工艺与材料应用
- **汽车工程**：汽车构造、汽车理论

知识库规模、分块与检索策略见 `docx/知识库与RAG语料.md`。机械原理、机械设计本轮没有新教材，
内容来自旧库按重叠去重重切；机械设计手册第 1–4 卷待转换完成后增量补入。
报名与团队信息在比赛侧资料中维护，不写入本仓库。
