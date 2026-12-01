# 机理智枢（MechMind Nexus）

大模型驱动的机械职教多智能体学习平台 —— 中国软件杯 A 组 A3「个性化资源生成与学习多智能体系统」参赛作品。

## 目录

```
mechmind-nexus/
├── server/     FastAPI 单体后端（SQLite + SQLModel）
├── web/        Vue 3 + TypeScript + Element Plus 前端
├── assets3d/   3D 资产（GLB 模型 + manifest）
├── models/     本地向量模型（git 忽略）
├── scripts/    dev 不入库；ops 与 migrations 入库
└── docx/       项目文档（技术方案真相源）
```

## 快速开始

```bash
# 配置（宿主只需 Docker，Python 与 Node 都在镜像里）
cp server/.env.example server/.env     # 填 JWT_SECRET 与管理员账号
sudo chown -R 10001:10001 server/data  # 容器以 UID 10001 运行

# 启动 / 停止 / 日志
docker compose up -d --build
docker compose down
docker compose logs -f api

# 改完代码重建（依赖层有缓存，约 20 秒；构建内含前端类型检查）
docker compose up -d --build

# 测试
docker compose run --rm --no-deps api python -m pytest -q
```

访问 `http://127.0.0.1:8000`。管理员口令在 `server/.env` 的 `MECHMIND_ADMIN_PASSWORD`。

## 当前状态

| 项 | 状态 |
|---|---|
| 后端 | `pytest` 全量通过（容器内跑，见 `docx/DEPLOY.md`） |
| 前端 | `vue-tsc --noUnusedLocals --noUnusedParameters` 零错误，`vite build` 通过 |
| 知识库 | 13 门课程 / 165 个章级知识点 / 21,523 条规范知识内容 |
| 检索 | SQLite FTS5 磁盘倒排 + BM25Plus 精确重排 ∪ 本地 Granite 向量 |
| 3D | 27 个资产（26 个 GLB + 1 个参数化图元） |
| 浏览器验收 | 真实 Chromium 手工验收；仓库不含前端 E2E 测试 |

## 五类智能体

| 智能体 | 职责 |
|---|---|
| 学习助手 | 单一入口：全库可见课程答疑 + 每轮提问后静默更新六维学习画像 |
| 资源生成 | 讲义 / 思维导图 / 测验 / 拓展阅读 / 动画脚本，全部带引用 |
| 路径规划 | 按画像与掌握度排序，生成学习路径 |
| 辅导答疑 | 检索不到课程资料时由模型用通用知识回答并声明来源性质 |
| 学习评测 | 客观题判定 + 主观题评分 + 掌握度 EMA 更新 |

## 关键设计

- **AI 不检索**：FTS5 + BM25Plus ∪ 向量确定性检索，AI 只拿候选与来源
- **AI 不造结构**：资源结构由确定性代码生成，AI 只填文字
- **资源生成必须有依据**：无依据返回 `refused` 不落库；证据冲突降置信并提示人工复核
- **降级可用**：无 LLM key 时全部功能走确定性模板（原文摘录），不会空白
- **无外部服务**：SQLite（含 FTS5 磁盘倒排）+ 本地向量模型，不需要 Redis / PostgreSQL / 消息队列；部署是一个 Docker 容器

## 文档

| 文档 | 内容 |
|---|---|
| `docx/README.md` | 技术方案（唯一真相源） |
| `docx/知识库与RAG语料.md` | 语料构成、分块与去重、已知限制 |
| `docx/DEPLOY.md` | 部署步骤与运维命令 |
| `docx/DECISIONS.md` | 仍在生效的决策与工程规则 |
| `docx/PROJECT.md` | 项目总览 |