# DECISIONS.md — 架构与工程决策

> 只记录**仍在生效**的决定、约束和已知限制。逐轮开发流水、过期数据与一次性排查过程不再保留；
> 当时的过程证据在 `scripts/archive/` 与版本历史里，这里只回答「现在为什么是这样」。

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
- 资源生成按同章知识点限定检索范围（`scope_kp_ids`）；范围内命中不足时退回全课程。
- **AI 不负责检索、不负责资源结构**：候选由确定性检索给出，结构由代码生成，LLM 只填文字。
- 无依据必须拒答（`refused: true` + 原因），证据冲突降置信并提示人工复核；所有生成内容带 citations。
- 知识库正文不出现出版社、作者、机构名等外部痕迹；授权信息只登记在文档与元数据里。

## 4. 3D 资产

### 4.1 管线

- CAD（STEP/IGES/STL）→ GLB：`scripts/step_to_glb.py` / `stl_to_glb.py`（OCP + trimesh）。
- 一个零件一个节点；CAD 里同一刚体被拆成多个 solid 时，用 `merge_glb_parts.py` 合并，
  否则求解器会把一个刚体当成两个构件。
- 回转件的节点原点必须落在自己的回转轴上（`rebase_glb_origins.py`）。旋转是绕节点自身原点发生的，
  原点在包围盒中心会让零件绕错误中心甩。
- 单模型 ≤ 5 MB；材质统一为钢灰金属（`metalness 0.85 / roughness 0.38`）。
- 几何没有 UV 却带贴图时，先清掉贴图再套统一材质——否则采样点恒为 (0,0)，模型全黑。

### 4.2 坐标与单位

- GLB 内最大边归一到 **1.0 场景单位**；`dimensions_mm` 是原始毫米尺寸，只用于算归一化系数。
- 运行时一律用归一化场景单位。`kinematics.points` 写毫米，加载时乘
  `1 / max(dimensions_mm)`（参数化资产用 `buildPrimitiveModel` 的 scale）。
- 节点位姿的基准是**根节点坐标系**：GLB 常在场景根与零件之间夹一层包装 group，
  直接读 `node.position` 会在包装层有缩放/平移时算错，必须先 `getWorldPosition` 再 `root.worldToLocal`。
- 运动学求解器与渲染几何必须共用同一套坐标；历史上两者差一个常量偏移 `(R(θ)−I)·c`，
  θ=0 时残差恰为 0，曾骗过自检。任何坐标换算改动都要用「从场景图读真实世界坐标」独立复核，
  不能只读求解器自己的关节簿记（它与写回逻辑共用同一套换算，会恒等通过）。

### 4.3 manifest

- 每个模型一份 `<中文模型名>.json`，放在 `assets3d/manifests/`；文件名用中文，不用 `.manifest` 后缀。
- 只保留运行时字段：`model_id`、`dimensions_mm`、`scale_to_unit`、`nodes`、`motions`、
  `explode`、`assembly_steps`、`primitive`、`kinematics`，以及必要的 `notes`。
- **来源、许可、转换工具、三角面数、耗时**不写进 manifest，统一登记在 `assets3d/README.md` 的台账。
- 节点字段：`label`（中文零件名）、`kp_id`（知识点绑定）；不保存 CAD 原始文件名。
- 零件清单只列顶层单位（`unitList`），不展开包装层，不显示三角面数；命名用教材口径
  （如「机架」「连杆」「小锥齿轮」），不编造型号、材料或标准件代号。

## 5. 运动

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

## 6. 权限与数据

- 三角色：学生 / 教师 / 管理员；JWT + bcrypt。
- `Asset3D.owner_id`：管理员可改全部，教师只能改自己上传的；服务端返回 `can_edit`。
- 列表对非管理员只给已发布；教师的 `include_drafts=true` 只放行自己的草稿。
- 3D 分类是数据（`mm_asset_category` + `asset_catalog.py` 播种），空目录也保留。
- 内容块只保留 `markdown`：`image / asset3d / quiz_ref` 曾只被 API 接受、前端只显示占位、库里 0 行，
  已从枚举与校验中删除。要加回来必须同时实现渲染与 payload 存在性校验。
- 删除媒体前必须同时检查 `MediaFile` 与 `Asset3D` 两类引用；被引用时返回 409，不删磁盘文件。
  内容寻址下两个媒体记录可能共享同一 `stored_path`，不能只按路径删。

## 7. 工程约定

- 直接改源文件，不做 `.bak` / `.orig` 备份；项目目录不留临时产物、日志、中间文件。
- 修问题按根因改，不打补丁、不保留并行旧路径；删功能时连同类型、字段、样式、调用点一起删。
- 验收必须在真实应用里做（真实 Chromium + 真实后端），不以脚本自检代替；自检要独立于被测实现。
- `scripts/` 顶层只放仍在使用的运维/转换/验收脚本；一次性历史脚本在 `scripts/archive/`，
  不可复跑，只作判据记录。
- 文档只保留现行有效内容：技术方案（`README.md`）、项目总览（`PROJECT.md`）、
  部署（`DEPLOY.md`）、本文件、语料说明（`知识库与RAG语料.md`）。进度、待办、交接这类流水不再维护。

## 8. 已知限制（如实记录）

- 齿轮传动只按传动比设定转速，**没有逐齿啮合仿真**；行星轮系用绝对转速声明，不进约束图。
- 空间机构（锥齿轮）与带槽销（点在线上）不在平面求解器能力内；后者需要新增关节类型。
- 3D 查看器以归一化尺寸显示，真实比例模式已移除。
- 浏览器必须用 `http://localhost:8000` 访问：`127.0.0.1` 与登录 cookie 的域不一致，会登录后掉线。
- 知识库仍有 OCR 未校对文本；公式页只做了机器审计 + 少量人工复核（详见语料说明）。
- Mica 问答卡片 22 份的授权仍在申请；未获授权时应删除该目录后重建索引。
- 历史 OCR 替换表曾把全库 36,529 处文本打成「（见图）」；2026-11-26 已按上下文恢复并重建
  30,075 个分块与向量。**不要重新运行 `scripts/archive/apply_ocr_fixes.py`**。