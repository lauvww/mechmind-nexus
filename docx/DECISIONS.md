# DECISIONS.md — 架构与工程决策

> 只记录**仍在生效**的决定、约束和已知限制。逐轮开发流水、过期数据与一次性排查过程不再保留；
> 当时的一次性脚本已删除，过程证据在版本历史里；这里只回答「现在为什么是这样」。

## 1. 项目边界

- 赛题：中国软件杯 A 组 A3「基于大模型的个性化资源生成与学习多智能体系统」。
- 交付形态：源码 + 可运行单体 + 文档 + 演示视频；不做硬件、不训练模型、不自研检测算法。
- **路线 C：自建精简单体**。曾评估 LearnHouse 二开（v5），因其 34.4 万行后端 / 20.5 万行前端 /
  81 张表，而本项目只需要约 15% 的能力，改为重写。
- 一稿多投红线：不复用 3D 大赛作品资产与已有国一成果；第三方素材只用公有领域、CC 协议、
  自撰或用户自备，来源与授权登记在文档中，不写进知识库正文。

## 2. 技术栈与运行方式

| 层 | 选型 |
|---|---|
| 后端 | FastAPI + SQLModel + SQLite，单进程 uvicorn |
| 前端 | Vue 3 + TypeScript + Element Plus + Vite |
| 3D | Three.js（GLTFLoader）+ 自写装配查看器 |
| 检索 | rank-bm25（字符二元组）+ 本地向量检索融合 |
| 导图 | markmap |
| LLM | 统一 Gateway：多供应商 OpenAI 兼容端点，Fernet 加密存 key，无 key 降级 |

- **不引入** Redis / PostgreSQL / Celery / Docker / LangGraph / LangChain / 向量数据库。
- Gateway 兼容性：部分 OpenAI 兼容网关（Sivan 的 step 渠道）即使请求 `stream: false`
  也返回 `text/event-stream`。非流式路径必须能聚合 SSE（`data:` 行 → 文本 + usage），
  不能假定 200 响应一定是 JSON；已有 `test_gateway_http.py` 的强制 SSE 用例覆盖。
- 生产由 FastAPI 托管 `web/dist`，单端口 8000；开发时 Vite 代理 `/api`。
- **只有一个 Python 环境**：项目根 `.venv`（后端、转换脚本、验收脚本共用）。
  脚本一律用 `.venv/bin/python` 或 `sys.executable`，不写死其他环境路径。

## 3. 检索与防幻觉

- 检索 = **BM25 ∪ 向量**融合，二者都在本机完成；不依赖外部检索服务。
- 分块按 Markdown 标题（`#`～`###`）切，一节一块；超长节才回退到句子边界。
  历史上 `MAX_CHUNKS_PER_DOC=500` 会静默丢长文档后半部分，已改为 20,000 并打 WARNING。
- **检索范围显式建模**：`services/knowledge/scope.py` 的 `RetrievalScope` 有三种——
  `GLOBAL_VISIBLE`（全部**已发布**课程，学习助手用）、`for_course(uuid)`（课程资料页）、
  `for_points(uuid, kp_ids)`（资源生成 / 学习路径）。不再用 `course_uuid=None` 隐式表示全库：
  那个写法看不出语义，也表达不了"全库可见"与"全库含草稿"的区别。BM25、向量矩阵、
  向量检索都共用同一份 scope，没有第二套实现。
- 资源生成按知识点限定检索范围（种子知识点 + `related`/`extension` 关联，可跨课程）；
  知识点范围内一条都没命中时**不退回整门课程**——跨章串味比少召回更糟。
- **知识库 v2 结构（2026-11-27）**：取消"资料（KnowledgeDocument）"与独立 Chapter 层。
  知识 = 规范知识内容（`mm_knowledge_chunk`，只存正文/哈希/类型/状态，不存书名、作者、
  出版社、文件名、原路径、页码、原文件哈希），内容与章级知识点多对多
  （`mm_chunk_knowledge_point`，core/supplementary/reference）；知识点之间用
  `mm_knowledge_point_relation` 表达 prerequisite（有向）/ related / extension（无向，按
  min/max 归一化去重）。课程过滤一律经关联表到 `mm_knowledge_point.course_id`，
  向量表和 BM25 索引都不再持有课程字段。旧库迁移脚本 `scripts/migrations/migrate_knowledge_v2.py`
  （幂等，`--dry-run`/`--apply`，备份写 `/tmp`）。
- **AI 不负责检索、不负责资源结构**：候选由确定性检索给出，结构由代码生成，LLM 只填文字。
- **学习助手不拒答**：检索不到课程资料时参考资料留空、由模型用通用知识回答并声明来源性质；
  引用只来自真实分块，模型知识不得伪装成课程资料。防幻觉靠证据分层，不是靠拒答。
- **资源生成仍严格执行"必须有资料"**：无依据时返回 `refused: true` + 原因、不落库，
  因为资源是要发给学生长期使用的产物，不能只有模型知识。证据冲突降置信并提示人工复核；
  所有生成内容带 citations。
- 知识库正文不出现出版社、作者、机构名等外部痕迹；授权信息只登记在文档与元数据里。
- **课程体系与教材入库（2026-11-28）**：正式课程固定 12 门，分三个方向；课程与章级知识点
  一一对应教材的真实章结构，**不为凑齐目录编造章节**。同一课程两本教材时（工程力学：
  理论力学 / 材料力学）保留各自真实章号，`code` 前缀区分；汽车构造上下册按真实章号连续合并。
  没有新教材的课程（机械原理、机械设计）沿用旧知识点，但内容必须"先去重叠、再重切"，
  不允许把带 19% 滑窗重叠的旧块原样搬入。旧库降级为补充来源：英文错配正文导出后删除，
  只保留新教材确实没有的中文补充内容，且挂载前过"中文占比 / 主题词重合"校验。
- **去重只依据字面证据**：`content_hash` 完全相同，或同知识点内 5-gram shingle 的
  Jaccard ≥0.95（含"短块 ≥95% 被长块覆盖且长度差 >1.5 倍"的包含关系）。0.75–0.95
  一律不删，只标 `duplicate_candidate`；向量余弦只用来发现候选，**不参与删除**——
  教材讲原理、手册讲强度计算、资料讲工艺，语义相似但知识价值不同。
- **辅助资料不占课程位**：机械设计手册按篇/正文主题挂到正式课程章节，`core` 只有一个，
  跨课程关系用 `supplementary`/`reference`；"润滑与轴承寿命""设备使用与维护"不再是课程。

## 4. 学习助手（合并答疑与画像）

- **一个页面、一个入口**：侧边栏「学习助手」。课程页不再有「智能辅导」子页；
  独立的「学习情况」页已删除。旧接口 `/tutor/*`、`/profile/chat`、`/profile`（对话）
  与 `ProfileMessage` 表一并删除，没有并行旧路径。
- **后端仍是两个 Agent**：`agents/tutor.py` 只回答专业问题；`agents/profile.py`
  只从提问里抽画像增量。两者共享 `user_id` 与同一份画像，互不写对方的数据。
- **画像抽取不做关键词判断**。有没有可记录的信息、记什么、置信度多少，全部由模型在
  固定 JSON 结构下判断；词表列不全，关键词前置过滤必然要不停打补丁。
  模型不可用或结构不合法时**跳过这次抽取**，不退回规则猜测——猜出来的画像会污染
  后续资源生成与路径规划，代价远大于"这次没记住"。
- **不做"自述 / 知识提问"分类**。那是同一类补丁：分类表只会越列越长，而且会与
  "资料不足时可用模型知识补充"的提示词自相矛盾。只有一条回答路径。
- 抽取与回答**并发**：回答流式生成的同时抽取在独立线程与会话里跑。跑完 → 流尾发
  `profile_updated`，前端只刷新左卡片；超时 → `done` 带 `profile_pending`，抽取继续
  在后台跑完，前端按这个标记做**有限轮询**，不凭时间猜测。抽取失败只记日志，
  不影响已经给出的回答。
- 画像写库：`revision` 乐观并发 + `last_evidence_hash` 去重；置信度只升不降，只补不覆盖。
- 提示词明确禁止"由提问内容推断学生水平"：学生问了齿轮题 ≠ 他掌握了齿轮。

## 5. 3D 资产

### 5.1 管线

- CAD（STEP/IGES/STL）→ GLB：服务端 `app/services/assets3d/converter.py`（OCP + trimesh）；
  `scripts/ops/step_to_glb.py` / `stl_to_glb.py` 只是批量/离线入口，不复制算法。
- 一个零件一个节点；CAD 里同一刚体被拆成多个 solid 时，用 `scripts/dev/assets3d/merge_glb_parts.py` 合并，
  否则求解器会把一个刚体当成两个构件。
- 回转件的节点原点必须落在自己的回转轴上（`scripts/dev/assets3d/rebase_glb_origins.py`）。旋转是绕节点自身原点发生的，
  原点在包围盒中心会让零件绕错误中心甩。
- 单模型 ≤ 5 MB；材质统一为钢灰金属（`metalness 0.85 / roughness 0.38`）。
- 几何没有 UV 却带贴图时，先清掉贴图再套统一材质——否则采样点恒为 (0,0)，模型全黑。

### 5.2 坐标与单位

- GLB 内最大边归一到 **1.0 场景单位**；`dimensions_mm` 是原始毫米尺寸，用于运动学换算与核对；GLB 在转换阶段已归一化，查看器不据此缩放。
- 运行时一律用归一化场景单位。`kinematics.points` 写毫米，加载时乘
  `1 / max(dimensions_mm)`（参数化资产用 `buildPrimitiveModel` 的 scale）。
- 节点位姿的基准是**根节点坐标系**：GLB 常在场景根与零件之间夹一层包装 group，
  直接读 `node.position` 会在包装层有缩放/平移时算错，必须先 `getWorldPosition` 再 `root.worldToLocal`。
- 运动学求解器与渲染几何必须共用同一套坐标；历史上两者差一个常量偏移 `(R(θ)−I)·c`，
  θ=0 时残差恰为 0，曾骗过自检。任何坐标换算改动都要用「从场景图读真实世界坐标」独立复核，
  不能只读求解器自己的关节簿记（它与写回逻辑共用同一套换算，会恒等通过）。

### 5.3 manifest

- 每个模型一份 `<中文模型名>.json`，放在 `assets3d/manifests/`；文件名用中文，不用 `.manifest` 后缀。
- 只保留运行时字段：`dimensions_mm`、`nodes`、`motions`、`explode`、`assembly_steps`、
  `primitive`、`kinematics`。归一化系数由 `1 / max(dimensions_mm)` 计算，参数化图元由
  构建结果给出；不写 `model_id`、`scale_to_unit`、`notes`。
- **来源、许可、转换工具、三角面数、耗时**不写进 manifest，也不进数据库——manifest 只描述几何与运动。
- 节点字段只有一个 `label`（中文零件名）；不保存知识点 id、CAD 原始文件名。
- 零件清单只列顶层单位（`unitList`），不展开包装层，不显示三角面数；命名用教材口径
  （如「机架」「连杆」「小锥齿轮」），不编造型号、材料或标准件代号。

## 6. 运动

两条独立通路，由 manifest 声明决定：

1. **声明式 `motions`**（齿轮类）：每个零件写 `{type, node, axis, rpm, parent?}`，
   每帧绕装配轴旋转。rpm 按传动比换算，外啮合反向；行星轮系用 `parent` 随行星架公转。
   这只是按传动比转，不逐齿模拟啮合，齿廓之间允许几何穿透。
2. **约束图 `kinematics`**（连杆/滑块类）：`bodies / points / constraints / drivers`，
   每帧解几何约束。未知量是相对建模位姿的增量，上一帧解作初值；解析雅可比 + LM 阻尼，
   加载时做自由度校核与 360° 预扫，无解在加载期报可读错误，不静默停摆。
   大角度跳变（切标签页回来）失败时，沿上一帧到目标角度二分逼近，避免跳到镜像分支。

支持的平面关节：`revolute`、`prismatic`、`distance`、`gear`、`belt`、`screw`、`cam`、`fixed`。
**不支持空间机构**：锥齿轮（轴交 90°）继续用 `motions`，不硬套平面求解器。
添加新机构 = 新增一份约束图 JSON，不改求解器代码。

## 7. 权限与数据

- 三角色：学生 / 教师 / 管理员；JWT + bcrypt。
- `Asset3D.owner_id`：管理员可改全部，教师只能改自己上传的；服务端返回 `can_edit`。
- 列表对非管理员只给已发布；教师的 `include_drafts=true` 只放行自己的草稿。
- 3D 分类是数据（`mm_asset_category` + `services/assets3d/catalog.py` 播种），空目录也保留。
- 内容块只保留 `markdown`：`image / asset3d / quiz_ref` 曾只被 API 接受、前端只显示占位、库里 0 行，
  已从枚举与校验中删除。要加回来必须同时实现渲染与 payload 存在性校验。
- 删除媒体前必须同时检查 `MediaFile` 与 `Asset3D` 两类引用；被引用时返回 409，不删磁盘文件。
  内容寻址下两个媒体记录可能共享同一 `stored_path`，不能只按路径删。

## 8. Server 与 Scripts 职责边界（2026-11-28 重构）

项目采用 **API / Models / Services / Core 四层 + Server / Scripts 分离**。

- **Server** 只保留产品运行所需的可复用代码：API、数据库模型、业务服务、Agent、
  检索引擎、通用文件处理、权限与基础设施。
- **Scripts** 负责开发阶段的数据整理、一次性资源制作、批量导入、数据库迁移与运维操作。
- **Server 可被 Scripts 调用；Server 不得导入 Scripts**。禁止用 `sys.path` 注入兼容旧路径，
  禁止为旧路径保留转发模块，禁止复制通用实现。

### 8.1 Services 分组规则

Services 根目录只保留五个业务分组，不再平铺业务文件：

```text
server/app/services/
├── knowledge/   入库（MD/TXT 解析、分块、哈希去重、知识点关联）、BM25、Granite 向量、
│                混合检索、证据判定、检索范围、向量索引
├── agents/      五类 Agent 业务实现 + runtime（生命周期/trace/RunContext）+ validators
├── llm/         gateway（OpenAI 兼容）、security（Key 加密 + BaseURL/SSRF）、async_bridge
├── assets3d/    converter（STEP/IGES/STL→GLB）、manifest、catalog
└── resources/   payload（学习资源统一输出契约）
```

规则：

1. 按**业务能力**分组，不按技术类型拆微型文件；也不为目录整齐把独立算法塞进巨型文件。
2. BM25、Embedding、Hybrid、Evidence、Vector Index 职责独立，不强行合并。
3. `core/security.py` 是用户认证，`llm/security.py` 是供应商安全，两者不得混用。
4. 公共输出契约（如 `resources/payload.py`）保留单一实现，生成、详情、列表共用。
5. 新增 Service 先判断归属分组；不属于五组的能力先讨论边界，不直接放回 Services 根目录。

### 8.2 目录划分

```text
server/app/          生产代码（uvicorn 唯一加载的部分）
server/tests/        pytest 与测试夹具（fixtures/、assets3d/ 验收脚本）
scripts/dev/         针对特定教材、数据批次或零件的一次性程序（corpus/、assets3d/、utils/）
scripts/ops/         可重复执行的运维：cli.py、重启、数据库维护、模型下载、索引校准、冒烟检查
scripts/migrations/  版本化的数据库结构迁移与需版本管理的一次性数据迁移
assets3d/  models/  data/   资源，不属于脚本
```

**判据：这段代码会不会被教师或学生在浏览器里触发？**

| 情况 | 归属 |
|---|---|
| 会 | `server/app/` |
| 不会，但每来一批新资料 / 新模型都要再跑 | `scripts/ops/` |
| 不会，且只对这一批数据有效 | `scripts/dev/`，完成后删除 |

十条规则：

1. 教师和学生实际使用的能力必须由 Server 提供，不得依赖开发脚本。教材解析、知识内容
   入库、检索、3D 资产转换与登记都在 API / Services 里；浏览器不会调用 `scripts/`。
2. 针对特定教材、数据批次或零件编写的一次性处理程序放入 `scripts/dev/`，不得放入 `server/app/`。
3. 可重复执行的模型下载、索引构建、索引校准等操作放入 `scripts/ops/`。
4. 数据库结构迁移采用独立、版本化的迁移脚本，放入 `scripts/migrations/`；应用启动不隐式执行。
5. Scripts 可以调用 Server 中的通用服务，**Server 不得导入或依赖 Scripts**。
6. 通用文件解析、知识分块、正文去重、CAD 格式转换等能力只实现一份，由 Server 提供；
   Scripts 通过调用这些能力完成批量处理。
7. 开发阶段的一次性脚本完成任务后应删除，不长期保留无实际用途的历史脚本。
8. 静态模型、Manifest、模型权重和课程数据属于资源，不属于脚本，放在对应资源目录。
9. 禁止将一次性数据整理、模型制作、教材映射及批量数据库操作逻辑放入 API、Agent 或通用 Service。
10. 新增代码必须先明确其运行场景和复用范围，再决定存放位置。

**3D 转换的边界**：STEP/IGES/STL → GLB 是**产品能力**，实现在
`server/app/services/assets3d/converter.py`，教师通过 `POST /assets3d/convert` 使用；
OCP 已列入 `server/requirements.txt`，但保持延迟导入，不拖慢启动。`scripts/ops/step_to_glb.py`
与 `stl_to_glb.py` 只是同一实现的命令行入口。针对特定模型的零件合并、人工原点调整、
特殊坐标修正、专用 Manifest 制作属于一次性程序，放 `scripts/dev/assets3d/`。

**教材导入的边界**：教师上传 **md/txt** 走 `POST /knowledge/chunks/upload`
（`services/knowledge/ingestion.py` 的切块、哈希去重与知识点关联），这是生产链路。
**PDF 前后端都不接受直接入库**——页眉页脚、OCR 错误与排版残留会污染知识库，必须先离线
转成 Markdown 并清理噪声。针对 `/opt/Book/MD` 这批教材的批量解析、章节映射、旧库清洗
属于 `scripts/dev/corpus/`，通用入库/去重仍调用 Server 服务。

**运维命令与迁移**：生产 CLI 在 `scripts/ops/cli.py`（model-fetch / index-build /
index-status / evidence-scan）。结构迁移在 `scripts/migrations/apply_light_migrations.py`：
版本记录在 `mm_schema_migration`，逐条事务提交、可重复执行、失败可从失败项继续；
全新库的用户名唯一索引由 `User` 模型上的 `Index` 随建表创建。

## 9. 工程约定

- 界面文案面向师生，不展示 UUID、模型/检索/索引/置信度等技术实现术语；课程列表以书籍封面形式呈现，课程简介写成正式课程介绍。
- 登录支持「邮箱或用户名」；用户名注册/修改时做唯一性校验，登录匹配大小写不敏感。
- 直接改源文件，不做 `.bak` / `.orig` 备份；项目目录不留临时产物、日志、中间文件。
- 修问题按根因改，不打补丁、不保留并行旧路径；删功能时连同类型、字段、样式、调用点一起删。
- 验收必须在真实应用里做（真实 Chromium + 真实后端），不以脚本自检代替；自检要独立于被测实现。
- **流式 UI 的响应式陷阱**：push 进 `ref([])` 的对象如果在回调里直接改**原始对象**，
  Vue 不会收到更新，delta 会一直攒到 done 才一次性渲染（表现为"流式输出其实是整段蹦出来"）。
  这类对象必须 `reactive(...)` 后再 push，或始终改数组里的代理对象。
- 推理模型（如 step-5-preview）先输出 `reasoning_content` 再输出正文；网关把两者分成
  `reasoning` / `delta` 两类事件，前端实时展示"思考过程"，结束后折叠，避免误判为"没有流式"。
  思考过程随 run.output 落库，`/tutor/history` 一并返回，刷新后仍可展开。
- 流式收尾要强制滚到底：思考块折叠会让内容高度变化，按"距底部 <120px 才滚"的规则会停在半路。
- Markdown 数学公式用标准 `@mdit/plugin-katex`（`$...$` 行内、`$$...$$` 块级），
  不再维护自定义美元符扫描器；公式字号按 KaTeX 字形放大到 1.3em，避免比中文小一号看不清。
  知识库里的 OCR 脏 `$` 由语料清理解决，不在渲染层做特判。
- **`scripts/dev/` 不进 git**（一次性程序，任务完成后删除）；`scripts/ops/` 与
  `scripts/migrations/` 必须入库——克隆后要靠它们建索引、跑结构迁移。生产运维命令是
  `scripts/ops/cli.py`。
- 文档只保留现行有效内容：技术方案（`README.md`）、项目总览（`PROJECT.md`）、
  部署（`DEPLOY.md`）、本文件、语料说明（`知识库与RAG语料.md`）。进度、待办、交接这类流水不再维护。

## 10. 已知限制（如实记录）

- 齿轮传动只按传动比设定转速，**没有逐齿啮合仿真**；行星轮系用绝对转速声明，不进约束图。
- 空间机构（锥齿轮）与带槽销（点在线上）不在平面求解器能力内；后者需要新增关节类型。
- 3D 查看器以归一化尺寸显示，真实比例模式已移除。
- 浏览器访问使用 `http://localhost:8000`（或部署域名）；认证是 Bearer + localStorage，不是 cookie；127.0.0.1/localhost 差异只影响 CORS/代理。
- 知识库仍有 OCR 未校对文本；公式页只做了机器审计 + 少量人工复核（详见语料说明）。
- 旧 PDF 转出的正文仍有 OCR 断词与错字，公式未逐页人工核对。
- **禁止再造单字/两字母 key 的全库替换脚本**：`机` / `4` / `CE` 这类 key 会命中正常词内部，
  破坏范围不可控。