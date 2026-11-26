# 机理智枢（MechMind Nexus）

大模型驱动的机械职教多智能体学习平台 —— A3「个性化资源生成与学习多智能体」参赛作品。

## 目录

```
mechmind-nexus/
├── server/     FastAPI 单体后端（SQLite + SQLModel）
├── web/        Vue 3 + TypeScript + Element Plus 前端
├── data/       RAG 语料核对产物（正式语料在 server/data/mechmind.db）
├── assets3d/   3D 资产规范与 manifest 示例
├── scripts/    转换、索引、服务重启与验收脚本（历史一次性脚本在 scripts/archive/）
└── docx/       项目文档（技术方案真相源）
```

## 快速开始

```bash
# 后端（首次启动自动建库 + 种子管理员）
./scripts/restart_api.sh          # 幂等启动，健康检查通过才返回

# 前端开发（可选，生产已由后端托管 web/dist）
cd web && npm run dev             # :5173

# 访问
open http://127.0.0.1:8000
```

默认管理员见 `server/.env` 的 `MECHMIND_ADMIN_EMAIL` / `MECHMIND_ADMIN_PASSWORD`。

## 当前状态

| 项 | 状态 |
|---|---|
| 后端 | 70 个业务端点，`app/` 约 1.2 万行，**238 项测试通过 / 1 项跳过** |
| 前端 | 11 个页面，`vue-tsc` 零错误，`vite build` 通过 |
| 知识库 | 896 份资料 / 30,075 块 / 30,075 条本地向量，BM25 + 向量融合可用 |
| 知识点 | 161 个（课程库当前值） |
| 浏览器验收 | 开发期用 Playwright + Chromium 手工验收；仓库不含前端 E2E 测试 |

## 五类智能体

| 智能体 | 职责 |
|---|---|
| 画像抽取 | 对话式采集六维学习画像（知识基础/认知风格/节奏/目标/薄弱/兴趣）+ 置信度 |
| 资源生成 | 讲义 / 思维导图 / 测验 / 拓展阅读 / 动画脚本，全部带引用 |
| 路径规划 | 按画像与掌握度排序，生成学习路径 |
| 辅导答疑 | 基于知识库回答，检索不到依据时**明确拒答** |
| 学习评测 | 客观题判定 + 主观题评分 + 掌握度 EMA 更新 |

## 关键设计

- **AI 不检索**：BM25 确定性检索，AI 只拿候选与来源
- **AI 不造结构**：资源结构由确定性代码生成，AI 只填文字
- **AI 不硬下结论**：无依据明确拒答，证据冲突降置信并提示人工复核
- **降级可用**：无 LLM key 时全部功能走确定性模板（原文摘录），不会空白
- **无外部依赖**：SQLite + 进程内 BM25，不需要 Redis / PostgreSQL / Docker

## 文档

| 文档 | 内容 |
|---|---|
| `docx/README.md` | 技术方案（唯一真相源） |
| `docx/知识库与RAG语料.md` | 语料构成、分块策略、已知限制 |
| `docx/DEPLOY.md` | 部署步骤与踩坑记录 |
| `docx/DECISIONS.md` | 决策记录与理由 |
