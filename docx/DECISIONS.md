# DECISIONS.md — 架构与工程决策

> 只记录**仍在生效**的决定与约束。实现细节见 `README.md`（技术方案）、
> `知识库与RAG语料.md`（语料）、`DEPLOY.md`（部署）。这里只回答「现在为什么是这样」。

## 1. 项目边界

- 中国软件杯 A 组 A3「基于大模型的个性化资源生成与学习多智能体系统」参赛作品。
- **自建精简单体**：不基于现成基座二次开发，只保留本项目真正用到的模块。
- 一稿多投红线：不复用 3D 大赛资产与已有国一成果；第三方素材只用公有领域、CC、自撰或
  用户自备，授权登记在文档，不写进知识库正文。

## 2. 技术栈与运行

| 层 | 选型 |
|---|---|
| 后端 | FastAPI + SQLModel + SQLite，单进程 uvicorn |
| 前端 | Vue 3 + TypeScript + Element Plus + Vite |
| 3D | Three.js（GLTFLoader）+ 自写装配查看器 |
| 检索 | SQLite FTS5（字符二元组磁盘倒排）+ BM25Plus 精确重排 ∪ 本地 Granite 向量 |
| 导图 | markmap |
| LLM | 统一 Gateway：OpenAI 兼容多供应商，Fernet 加密存 key，无 key 降级 |

- **不引入** Redis / PostgreSQL / Celery / LangGraph / LangChain / 向量数据库。
- **部署形态：Docker 单容器**。镜像只装代码与依赖（约 580 MB）；数据库、上传文件、
  `.jwt_secret` 与 118 MB 向量模型全部挂卷，重建镜像不丢数据。宿主机不需要 Python 或 Node。
- **开发就是同一个镜像**：改完代码 `docker compose up -d --build`（依赖层有缓存，约 20 秒），
  测试在容器里跑。前端类型检查在镜像构建阶段（`vue-tsc` 失败即构建失败）。
- **单进程，不设多 worker**：FTS5 倒排在 SQLite 磁盘上，进程内只保留可见 id/统计缓存
  与一份 33 MB 全库向量矩阵（实测峰值约 0.57 GB）；多 worker 仍会让 ONNX 模型与矩阵成倍。
  并发靠单进程的线程池足够。
- Gateway 必须容错：部分网关即使 `stream: false` 也返回 SSE，非流式路径要能聚合 `data:` 行。
- 生产由 FastAPI 托管 `web/dist`，单端口 8000。

## 3. 知识库与检索

- 检索 = **FTS5 召回 + BM25Plus 精确重排 ∪ 向量**，全部本机完成。
- **范围显式建模**：`services/knowledge/scope.py` 的 `RetrievalScope` —— `GLOBAL_VISIBLE`
  （学习助手，只含已发布课程）/ `for_course`（课程资料页）/ `for_points`（资源生成、路径）。
  FTS5 过滤、向量矩阵、向量检索共用同一份 scope；不用 `course_uuid=None` 隐式表示全库。
- 资源生成限定在知识点范围（种子 + related/extension，可跨课）；一条都没命中时
  **不退回整门课**——跨章串味比少召回更糟。
- **结构 v2**：没有独立的「资料」与「章」表。正文在 `mm_knowledge_chunk`，只存正文/哈希/
  类型/状态，**不存书名、作者、出版社、文件名、路径、页码**；内容与章级知识点多对多
  （`mm_chunk_knowledge_point`，core/supplementary/reference）；知识点关系用
  `mm_knowledge_point_relation`（prerequisite 有向，related/extension 无向）。
- **13 门正式课程**，按真实教材章结构建知识点，不为凑目录编造章节；工程力学（理论力学 +
  材料力学）与汽车构造（上下册）保留真实章号，用 `code` 前缀区分；液压与气动是正式课程，
  机械设计手册第 1–7 卷才是辅助资料。
- **AI 不负责检索、不负责结构**：候选由确定性检索给出，结构由代码生成，LLM 只填文字。
- **学习助手不拒答**：检索不到就留空参考资料，由模型用通用知识回答并声明来源性质。
- **资源生成必须有依据**：无依据返回 `refused` 不落库；内容带 citations，证据冲突降置信。
- **去重只依据字面证据**：`content_hash` 相同（数据库唯一索引兜底），或同知识点内
  5-gram Jaccard ≥0.95。0.75–0.95 只标 `duplicate_candidate`，不删；向量余弦只发现候选，
  不参与删除。
- **可见性只有一个入口**：`scope_links` 同时要求内容 `published + approved`、知识点
  `published`；`for_points` 的关联扩展只能到已发布课程（当前课程允许是教师备课中的草稿）。
- **缓存按课程失效，不全清**：`invalidate_retrieval(course_uuids=[...])` 只清受影响的课程
  范围 + 全部知识点范围（知识点范围按关系扩展、可能跨课，逐个判断不划算）；
  草稿课导入传 `affects_global=False`——全库范围只含已发布课程。说不清影响谁时（索引重建、
  批量导入）才全清。
- **FTS5 倒排不占进程内存**：倒排在 SQLite 磁盘上，查询只按 scope 读候选；进程内缓存
  可见 chunk id 与查询词统计。全库向量矩阵只有一份（33 MB），加载走一把全局构建锁，
  scope 只存行索引，不再按课程各建一份完整矩阵。
- **查询编码 1 线程、建索引 8 线程**：服务进程一次只编码一条查询，ONNX 多线程没有并行收益，
  8 线程时还会在两次推理之间自旋烧掉约 0.24 核；批量建索引是独立进程
  （`index-build --threads 8`）。同理 `OPENBLAS_NUM_THREADS=1`——矩阵乘只有 21,523×384 量级。
- **共享内容的写权限**：一段正文可被多门课关联；修改或删除必须能编辑**所有**关联课程，
  否则 403。不按「第一条关联」判权限。
- **知识点关系**：跨课程关联到草稿知识点时，目标课程必须由当前用户可编辑；删除无向关系
  允许任意一端有编辑权的人操作。

## 4. 学习助手

- **一个页面、一个入口**：侧边栏「学习助手」，没有并行的旧路径。
- **后端两个 Agent**：`agents/tutor.py` 只回答，`agents/profile.py` 只抽画像，共享
  `user_id` 与同一份画像，互不写对方数据。
- **画像抽取不做关键词判断**：有没有可记录的信息、记什么、置信度多少，全由模型在固定
  JSON 结构下判断。模型不可用或结构不合法就跳过这次抽取，不退回规则猜测。
- **不做「自述 / 知识提问」分类**：只有一条回答路径。
- 抽取与回答并发：流尾发 `profile_updated`；超时发 `done` + `profile_pending`，前端有限
  轮询，不凭时间猜。
- 画像写库：`revision` 乐观并发 + `last_evidence_hash` 去重；置信度只升不降，只补不覆盖。
- 提示词禁止「由提问推断水平」：学生问了齿轮题 ≠ 他掌握了齿轮。
- 运行记录有终态保护：`cancelled` 不覆盖已写入的 `succeeded/degraded/failed/refused`；
  进程启动时把遗留的 `running` 统一收尾为 `failed`（单进程部署，不存在仍在执行的线程）。

## 4.1 课程学习中心

- **课程页一分为三**：学习首页 `/courses/:uuid`、章节工作区
  `/courses/:uuid/chapters/:kpId`、课程维护 `/courses/:uuid/manage`。学习视图不显示知识点
  编码、chunk 数、数据库 id、发布状态与编辑删除；维护能力仅课程负责人/管理员，后端逐请求校验。
- **章节进度单独建表** `mm_knowledge_point_progress`，唯一约束 `(user_id, knowledge_point_id)`。
  `not_started` 只是“无记录”的展示口径，不落库；首次进入写 `in_progress`，重复进入只更新
  `last_accessed_at`，`completed` 只能由「完成本章」或完成学习路径中对应步骤写入，永不打回。
- **进度与掌握度分开**：课程进度按真实章节记录计算；掌握度复用 `mm_mastery_record` 的 EMA，
  没有记录显示“暂无掌握度记录”，不默认 0，不因阅读完成认为掌握。
- **学习建议只用真实数据**：续学按“最近未完成 → 当前学习路径下一步 → 薄弱章节 →
  第一个未开始 → 全部完成推荐复习”；复习只来自 `attempts > 0` 且掌握度低于既有阈值；
  前置知识只查 `mm_knowledge_point_relation` 的 `prerequisite`，不臆造关系。
- **章节正文按关联分区**：core / supplementary / reference，与检索同一套
  `published + approved` 口径；不显示书名、文件名，前端不渲染 chunk id 与数据库堆列。
- **章节正文分页**：详情接口只返回 `section_summary`（总数 + 首屏 20 条），剩余正文走
  `GET /courses/{uuid}/chapters/{kp}/sections/{section}`；顺序由
  `mm_chunk_knowledge_point.order_index` 决定（导入顺序），不按标题重排、不截断正文。
  前端按**实际已取到的条数**算剩余，不按批次计数。
- **章节目录顺序**：只有 `sort_order` 优先、`id` 兜底，**不按 `chapter_no` 全局排**。
  一门课合并两本教材时（工程力学 = 理力 + 材力）两本书章号都从 1 开始。
- **进度写入是原子 upsert**：`services/agents/progress.py` 用单条
  `INSERT ... ON CONFLICT DO UPDATE`，不先查后插——双击/双标签页并发首触时先查后插必现
  唯一约束异常。
- **课程接口单挂载**：课程/知识点接口只挂在 `/api/v1/mechmind/courses`，`/api` 只保留认证与媒体。
- **课程归属**：新课程 owner 必填（导入脚本写管理员）；管理员可通过
  `PATCH /courses/{uuid}/owner` 转移，空 owner 一律归管理员。
- **教材分组**：一门课合并多本教材时用 `group_label`（理论力学/材料力学）区分重复章号，
  前端目录显示分组标签，不靠特判。
- **章节没有简介**：知识点只有 `code / title / chapter_no / sort_order / group_label`，
  没有 `description`，前端不显示「本章暂无简介」这类占位。课程简介保留。
- **章节页左侧目录 + 右侧 AI 助教**：目录按 `group_label` 分组列出本课程全部章节，可收起，
  点击直接跳转；AI 助教是参与布局的 sticky 侧栏（不是模态抽屉——弹窗会锁住页面，而这里要
  「一边看知识点一边问」），开合状态跨章保持；窄屏自动收目录，≤1200px 时侧栏改为贴右浮层。
- **子页面都有「返回课程」**：学习资源 / 学习路径 / 练习测评 / 课程资料顶部一行文本按钮。

## 5. 3D

- **服务端不做 CAD 转换**：3D 资产只接受 GLB，STEP/IGES/STL 由教师在三维建模软件里导出后
  上传。理由：转换后仍要手写 manifest，普通教师没有这个精力；CAD 内核（OCP + vtk）让运行时
  依赖多出 1.2 GB。建模软件里的零件合并、原点修正由建模者在导出前完成。
- 一个零件一个节点：同一刚体被拆成多个 solid 会让求解器当成两个构件。回转件的节点原点要
  落在自身回转轴上，否则零件绕错误中心甩。
- 单模型 ≤50 MB（与媒体上传上限一致）；材质统一钢灰金属（`metalness 0.72 / roughness 0.3`）。**必须有环境反射**：
  场景用 `RoomEnvironment` + `PMREMGenerator` 生成程序化环境贴图（不加载 HDR 文件），
  渲染器开 ACES 色调映射。金属表面没有 environment 时只剩黑色。几何没有 UV 却带贴图时
  先清贴图，否则采样点恒为 (0,0)，模型全黑。
- **点击拾取**：画布上单击（位移 ≤6px，拖动旋转不算）射线拾取零件，弹名称气泡 4 秒后
  自动收起；同时高亮该零件并同步零件清单的选中行。空白处单击收起气泡并清除高亮。
- **基准面与剖切**：三张基准面（法向 X/Y/Z）过包围盒中心、按该轴截面尺寸铺开、默认隐藏；
  剖切用 three.js 逐材质裁剪，用户选面 + 拖位置 + 反向。三个裁剪平面**常驻材质**，停用时把
  `constant` 推到包围盒外——增删平面会改变着色器里的裁剪数量，触发全材质重编译，切一次卡一下。
  剖切期间材质改成双面渲染：零件是封闭壳体，单面时切开只能看到背景，看不到内壁。
  换资产时剖切状态归零，否则上一件的相对位置会套到新模型上。
- **坐标**：GLB 内最大边归一到 1.0；`dimensions_mm` 是原始毫米尺寸，用于运动学换算与核对。
  节点位姿以根节点坐标系为准（`getWorldPosition` → `root.worldToLocal`）。
- **manifest**：`assets3d/manifests/<中文模型名>.json`，只保留 `dimensions_mm`、`nodes`、
  `groups`、`motions`、`explode`、`assembly_steps`、`primitive`、`kinematics`；节点只有一个 `label`。
  来源、许可、转换工具、三角面数不写进 manifest，也不进数据库。

## 6. 运动

两条独立通路，由 manifest 声明决定：

1. **声明式 `motions`**（齿轮类）：`{type, node, axis, rpm, parent?}`，按传动比转，
   不逐齿模拟啮合，允许齿廓几何穿透。`type: translate` 用 `profile`（毫米位移采样）驱动
   从动件，`rpm` 表示每分钟走几个周期；`type: path` 让节点下的每个连通分量沿闭环路径
   移动并转向，用于同步带齿和链节，不为单个模型写专用动画代码。
2. **约束图 `kinematics`**（连杆/滑块类）：`bodies / points / constraints / drivers`，
   逐帧解几何约束；解析雅可比 + LM 阻尼，加载期做自由度校核与 360° 预扫，无解报可读错误。

支持 `revolute / prismatic / distance / gear / belt / screw / cam / fixed`。
**不支持空间机构**：锥齿轮继续用 `motions`。新增机构 = 新增约束图 JSON，不改求解器。
`groups` 把同一类连接件归为一个装配单元：零件树同父级，爆炸同方向同距离，装配一次回位一组；
`explode.mode: custom` 按组给不同方向，让箱体、端盖、轴系、齿轮分别让开，避免全部沿一个方向
简单拆开、看不到内部。同轴组件（轴承、链节、同步带）用 `explode.mode: stack`：按装配步骤逆序
从外到内分层，层距按真实投影宽度计算，避免穿模；`stagger` 可让各层左右错开。

## 7. 权限与数据

- 三角色：学生 / 教师 / 管理员；JWT + bcrypt，改密后旧 token 立即失效。
- 教师可以查看所有草稿课程与资源（协作备课），但写操作只允许课程 owner 或管理员；
  这是明确的权限规则，不是水平越权。
- 登录失败按 IP 与账号双维度限速；正确密码可以穿透账号锁定，避免知道账号就能把管理员锁死。
  IP 阈值高于账号阈值，避免 NAT 下误伤整片网络。
- `Asset3D.owner_id`：管理员可改全部，教师只能改自己上传的；服务端返回 `can_edit`。
- 非管理员只看已发布；教师 `include_drafts=true` 只放行自己的草稿。
- 3D 分类是数据（`mm_asset_category`，由 `services/assets3d/catalog.py` 播种），空目录保留。
- 内容块只保留 `markdown` 一种类型；要新增类型必须同时实现渲染与 payload 存在性校验。
- 删除媒体前同时检查 `MediaFile` 与 `Asset3D` 引用，被引用返回 409；内容寻址下多条记录
  可能共享同一路径，不能只按路径删文件。删除时先提交元数据、再删磁盘，提交后重新检查引用。
- LLM 供应商最多一个 `is_default`，由部分唯一索引兜底；创建/更新默认标记在同一事务内
  先清旧默认再写新值。
- 掌握度写入用 SQLite 原子 upsert（`ON CONFLICT(user_id,kp_id)`），并发批改不丢 `attempts`；
  同一用户/课程并发生成路径时，唯一索引冲突回滚重试一次，仍冲突返回 409。
- 局部更新统一走 `apply_patch`：显式 `null` 写 NOT NULL 列返回 422，可空列才允许清空。
- API 输出时间统一 `iso_utc()`（naive UTC 补 `Z`）；数据库仍存 naive UTC，trace 与向量
  `built_at` 也用 UTC 序列化。

## 8. Server 与 Scripts

`api / models / services / core` 四层是运行时，`scripts/` 是开发与运维。

```text
server/app/services/
├── knowledge/  入库、FTS5/BM25Plus、Granite、混合检索、证据、范围、向量索引
├── agents/     五类 Agent + runtime（生命周期/trace）+ validators
├── llm/        gateway、security（Key 加密 + SSRF）、async_bridge
├── assets3d/   catalog（分类目录）
└── resources/  payload（资源统一输出契约）
```

规则：

1. Services 根目录只放这五个分组；FTS5/BM25Plus / Embedding / Hybrid / Evidence /
   Vector Index 职责独立，不强行合并。
2. `core/security.py` 是用户认证，`llm/security.py` 是供应商安全，不混用。
3. **Server 可被 Scripts 调用，Server 不得导入 Scripts**；不留转发模块，不复制实现。
4. 判据：会被教师/学生在浏览器触发 → `server/app/`；不会但要反复跑（模型下载、索引构建、
   索引标定）→ `scripts/ops/`；只对这一批数据有效 → `scripts/dev/`，完成即删。
5. `scripts/dev/` 不进 git；`scripts/ops/` 与 `scripts/migrations/` 必须入库——克隆后要靠
   它们建索引、跑结构迁移。
6. 结构迁移版本化在 `scripts/migrations/`（`mm_schema_migration` 记录版本，逐条事务提交，
   可重复执行）；应用启动不隐式迁移。
7. 生产运维命令统一走 `scripts/ops/cli.py`：model-fetch / index-build / index-status /
   fts（status/rebuild/check/optimize）/ evidence-scan；一律在容器里跑
   （`docker compose run --rm api python scripts/ops/cli.py ...`）。

边界：

- **3D**：只接受 GLB，服务端不做 CAD 转换（见第 5 节）。
- **教材**：教师上传 **md/txt** 走 `POST /knowledge/chunks/upload`
  （`services/knowledge/ingestion.py`）。**PDF 前后端都拒绝**，必须先离线转 Markdown 并
  清掉页眉页脚与 OCR 噪声；批量教材解析与旧库清洗在 `scripts/dev/corpus/`，通用入库与
  去重仍调用 Server 服务。

## 9. 工程约定

- 面向师生的界面不出现 UUID、模型、检索、索引、置信度等技术术语；课程以书籍封面呈现。
- **过程信息默认折叠**：处理过程、参考内容都是审计信息，不是学习内容。用原生 `<details>` /
  可点标题实现，默认收起；生成中「处理过程」自动展开，结束自动收起（用户手动开合后不再
  自动干预）。
- 列表页与详情弹窗不留整行 header：标题与筛选并排，内容区优先。思维导图支持右上角全屏
  （原生 Fullscreen API，退出后重新 fit）。
- 登录支持邮箱或用户名，大小写不敏感；用户名唯一。
- 直接改源文件，不做 `.bak` / `.orig`；项目目录不留临时产物、日志、中间文件。
- 按根因修，不打补丁、不留并行旧路径；删功能时连同类型、字段、样式、调用点一起删。
- 验收在真实应用里做（真实 Chromium + 真实后端），不以脚本自检代替。
- **测试只覆盖行为与回归**：不测常量、配置默认值、私有辅助的中间量——这类断言防不住任何
  真实回归，只增加维护成本；同一个规则只在一层验证（边界值优先于重复的等价用例）。
- 流式 UI：push 进 `ref([])` 的对象必须 `reactive` 后再 push，否则 delta 会攒到 done
  才一次性渲染。
- 推理模型先出 `reasoning_content` 再出正文，网关分 `reasoning` / `delta` 事件；思考过程
  随 run 落库，刷新后仍可展开。流式收尾强制滚到底（思考块折叠会改变高度）。
- 数学公式用 `@mdit/plugin-katex`（`$...$` 行内、`$$...$$` 块级），字号 1.3em；
  渲染层不为脏 `$` 做特判，由语料清理解决。
- **禁止单字或两字母 key 的全库替换**：会命中正常词内部，破坏范围不可控。

## 10. 已知限制

- 齿轮只按传动比转，没有逐齿啮合仿真；行星轮系用绝对转速声明，不进约束图。
- 空间机构（锥齿轮）与带槽销不在平面求解器能力内。
- 3D 查看器只做归一化显示，没有真实比例模式。
- 认证是 Bearer + localStorage，不是 cookie。
- 旧 PDF 正文仍有 OCR 断词与错字，公式未逐页人工核对；机械设计手册第 1–4 卷与液压教材
  已补入，篇级归属按表格编号纠正，仍建议检索抽查。
- 机械原理、机械设计没有新教材，正文来自旧库重建（去重叠后重切）。
