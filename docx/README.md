# 机理智枢 —— 技术方案

> 面向机械职业教育的多智能体学习平台 · 中国软件杯 A 组 A3 参赛作品。

## 1. 项目一句话

对话构建学生画像 → 多智能体生成**讲解文档、思维导图、题库、拓展阅读、交互式 3D 机构动画**
五类资源 → 动态规划学习路径 → AI 辅导伴学 → 练习评测闭环 → 教师审核把关。

对应 A3 官方要求：画像 ≥6 维、资源 ≥5 类、学习路径与推送、智能辅导、学习效果评估；
非功能性要求防幻觉、内容安全、流式输出与进度追踪。

## 2. 技术栈

| 层 | 选型 |
|---|---|
| 后端 | FastAPI 单体（Python 3.12+），SQLModel + SQLite 单文件 |
| 前端 | Vue 3 + TypeScript + Element Plus + Vite |
| 3D | Three.js（GLTFLoader）+ 自写装配查看器 |
| 检索 | SQLite FTS5 + BM25Plus 精确重排 ∪ 本地 Granite 向量，加权融合 |
| 导图 | markmap |
| 智能体 | 自建五类 Agent + 顺序编排 + SSE 执行轨迹 |
| LLM | 统一 Gateway：多供应商 OpenAI 兼容端点，Fernet 加密存 key，无 key 降级 |
| 认证 | JWT + bcrypt，三角色（学生 / 教师 / 管理员） |
| 测试 | pytest；关键链路用真实 Chromium 验收 |

**四条不引入**：Redis/Celery 消息队列、PostgreSQL/向量数据库、LangGraph/LangChain、
模型训练与自研检测算法。生产单进程 uvicorn，由 FastAPI 托管 `web/dist`，单端口 8000。

## 3. 系统架构

```text
前端 web/（Vue 3 + Element Plus + Three.js + markmap）
  学生：课程 / 学习助手 / 资源 / 3D 机构 / 路径 / 练习
  教师：资源审核 / 知识库 / 3D 资产
  管理：LLM 供应商 / 用量 / 用户
        │ REST + SSE
后端 server/（FastAPI 单体）
  api/       auth · courses · knowledge · assistant · resources · paths
             assess · assets3d · media · admin_llm · runs · learning
  services/  knowledge · agents · llm · assets3d · resources
  core/      security · deps · sse
        │
   SQLite 单文件 + 本地向量        LLM 供应商（OpenAI 兼容）
```

## 4. AI 的角色与边界

| Agent | 职责 |
|---|---|
| 画像 | 从对话抽取六维特征（知识基础/认知风格/学习节奏/目标/薄弱点/兴趣），每维带置信度 |
| 资源 | 基于检索候选生成讲解文档、导图、题库、拓展阅读 |
| 路径 | 画像 + 掌握度 + 知识点依赖 → 有序路径并动态调整 |
| 辅导 | 全库可见范围答疑，回答可带引用 |
| 评测 | 批改、掌握度更新（EMA）、薄弱点回流 |

防幻觉的做法：

- 检索由 FTS5/BM25Plus ∪ 向量确定性完成，LLM 只拿候选，**不负责检索**。
- 资源结构由代码生成，LLM 只填文字，**不负责结构**。
- **学习助手不拒答**：检索不到课程资料就留空参考资料，由模型用通用知识回答并声明来源性质。
- **资源生成必须有依据**：无依据返回 `refused` 不落库；生成内容带 `citations`，证据冲突降置信。
- 3D 渲染由 Three.js 确定性完成；不训练任何模型，纯 API 调用。

## 5. 目录结构

```text
mechmind-nexus/
├── server/
│   ├── app/
│   │   ├── main.py / config.py / db.py
│   │   ├── models/       user · course · knowledge · content · resources · progress
│   │   │                 runs · profile · vector · asset_category
│   │   ├── api/          auth · courses · knowledge · assistant · resources · paths
│   │   │                 assess · assets3d · media · admin_llm · runs · learning
│   │   ├── services/     knowledge/ agents/ llm/ assets3d/ resources/
│   │   └── core/         security · deps · sse
│   ├── data/             SQLite 与上传目录（git 忽略）
│   ├── tests/            pytest + fixtures/ + assets3d/ 验收脚本
│   └── requirements.txt
├── web/                  Vue 3 + Element Plus + Vite
├── assets3d/             GLB 模型与 manifest
├── models/               本地向量模型（git 忽略）
├── scripts/              dev 不入库；ops 与 migrations 入库
└── docx/                 技术方案、部署、语料、决策
```

命名：Python 蛇形 + 类型注解 + 中文 docstring；TS camelCase / 组件 PascalCase；
GLB 与节点名用语义名（热点/运动挂节点名，不用索引号）。

## 6. 功能范围

已实现：三角色账户 / 课程与章级知识点 / 知识库导入与检索 / 五类 Agent 与 SSE 轨迹 /
对话式画像 / 讲解文档 / 思维导图 / 题库 / 拓展阅读 / 交互式 3D 动画 / 学习路径 /
AI 辅导 / 练习评测 / 个性化课程学习中心（学习首页、章节工作区、章节进度、掌握度、
智能续学建议）/ 教师端（资源审核、知识库、3D 资产、课程维护）/ 管理端（LLM、用量、用户）/
防幻觉与内容安全 / 降级模式 / 测试套件。

暂不排期：短视频讲解合成、移动端适配。

## 7. 三维资产

- **服务端只收 GLB**，不做 CAD 转换：STEP/IGES/STL 由教师在三维建模软件里导出 GLB
  再上传（保留装配层级、节点名与材质）。运行时不引入 CAD 内核，依赖里没有 OCP / vtk。
- 参数化图元：机构可用 `primitive` JSON 直接生成几何，无 GLB，体积从 MB 级降到 KB 级。
- 查看器：`web/src/three/assemblyViewer.ts` + `Asset3DViewer.vue`。零件清单、爆炸、
  声明式 `motions` 与约束图 `kinematics`、装配演示、三张基准面与剖切、视角预设、统一钢灰材质。
- manifest 只描述几何与运动：`dimensions_mm` / `nodes` / `motions` / `explode` /
  `assembly_steps` / `primitive` / `kinematics`。不记来源、许可与转换信息。
- 齿轮只按传动比转，不逐齿啮合；空间机构（锥齿轮）不进平面求解器。

## 8. 知识库

- 13 门课程、165 个章级知识点、21,523 条规范知识内容、22,500 条知识点关联。
- 上传只接受 **Markdown / 纯文本**：按标题分块 → 哈希去重 → 知识点关联。
  **PDF 前后端都拒绝**，必须先离线转 Markdown 并清理页眉页脚与 OCR 噪声。
- 正文不带书名、作者、出版社、文件名、路径、页码；授权信息只在文档里登记。
- 检索 = FTS5 召回 + BM25Plus 精确重排 ∪ 向量，范围由 `RetrievalScope` 显式描述
  （全库可见 / 单课 / 知识点）。
- 去重只按字面：`content_hash` 相同或 5-gram Jaccard ≥0.95；0.75–0.95 只标记不删。

## 9. 工程规范

- **开源与素材合规**：不复制第三方项目代码；第三方素材只用公有领域、CC、自撰或用户自备，
  来源与许可在提交文档登记。
- **密钥**：只走 `.env` / 环境变量；不进文档、脚本、日志、git；供应商 key 入库前加密。
- **降级**：无 API Key 时 FTS5/BM25Plus + 模板资源，全流程可演。
- **测试**：pytest 覆盖编排/检索/画像/评测/防幻觉/降级/权限；关键链路真实 Chromium 验收。
- **提交物**：PPT + 源码 + 可运行文件 + ≤7 分钟视频 + 开发/测试说明。

## 10. 当前状态

- 后端：认证、课程、知识库、五类 Agent、评测、3D 资产、课程学习中心、管理端全部可跑；
  `pytest` **338 passed**（含 FTS5/BM25Plus 离线一致性基准）。
- 前端：`vue-tsc --noUnusedLocals --noUnusedParameters` 零错误，`vite build` 通过。
- 知识库：13 门课 / 165 知识点 / 21,523 条内容 / 22,500 条关联；向量索引按需重建。
- 3D：27 个资产（26 个 GLB + 1 个参数化图元），全部在真实 Chromium 验收。
- 课程学习中心：学习首页 `/courses/:uuid`、章节工作区
  `/courses/:uuid/chapters/:kpId`、课程维护 `/courses/:uuid/manage`；
  章节进度落 `mm_knowledge_point_progress`（唯一约束 user_id + knowledge_point_id），
  当前结构迁移版本 v24；掌握度复用 `mm_mastery_record` 的 EMA，不另设算法。
  章节详情按 `order_index` 排序并只返回首屏摘要，正文走分页接口按需加载。
  课程由两本教材合并时用 `group_label` 区分重复章号（工程力学：理论力学/材料力学）。

细节见 `DECISIONS.md`（决策）、`DEPLOY.md`（部署）、`知识库与RAG语料.md`（语料）。
