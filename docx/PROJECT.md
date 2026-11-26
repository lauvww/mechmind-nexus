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

- 源码：`server/`（FastAPI）、`web/`（Vue3）；本项目新增 `assets3d/`、`data/courses/`、`scripts/`
- 配置：`server/.env`（不提交）；LLM 供应商可经管理端加密入库
- 文档：`docx/`（技术方案 `docx/README.md` 为唯一真相源）
- 测试：`server/tests/`（pytest）
- 3D 资产：`assets3d/`（GLB + manifest）；转换脚本 `scripts/step_to_glb.py`
- 知识库：`data/courses/<course_slug>/`
- 无二开基座遗留（`base/` 已删除）

## 验证方式

- 构建：`cd web && npm ci && npm run build`；`cd server && ../.venv/bin/python -m pytest -q`
- 测试：pytest 全覆盖 + 关键链路真实 Chromium 验收
- 本地运行：`bash scripts/restart_api.sh`（单端口 8000，FastAPI 托管 dist）；降级模式（无 Key）全流程可演

## 安全规则

- 不在文档中记录密钥、token、cookie、password、secret 或账号凭证；只走 `.env`/环境变量。
- 删除、覆盖、发布、部署上线前必须先确认。

## 课程范围

已建 7 门课程：机械设计、机械原理、工程力学与动力学、机械制造工艺、材料与热处理、
润滑与轴承寿命、设备使用与维护；知识库规模与授权见 `docx/知识库与RAG语料.md`。
报名与团队信息在比赛侧资料中维护，不写入本仓库。
