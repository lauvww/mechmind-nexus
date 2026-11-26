# assets3d — 三维模型库（内置演示资产）

> 规范细节以 `docx/README.md` §7 为准；本文件是资产维护者的速查表。

## 规则

1. **只放 GLB（终态）**。STEP/STP/IGES 等源文件不放这里；转换用 `scripts/step_to_glb.py`（OCP/OpenCASCADE 无头 + trimesh，离线一次性，**不再依赖 FreeCAD**）。
2. **节点命名即挂载点**：GLB 内节点用语义化蛇形名（`gear_1`、`shaft`、`housing`、`cover`……）；热点标注、爆炸视图、运动脚本全部挂节点名，**不允许用索引号**。转换器把 CAD 产品名清洗成蛇形作为节点名，原始名只用于生成 `label`。
3. **大小预算**：单模型 ≤ 5 MB（演示级减面）；库总量 ≤ 50 MB。
4. **每个模型必须配 manifest**（见 `manifests/`），声明运动脚本、热点、关联知识点；没有 manifest 的 GLB 不允许入库。
5. **来源与许可**登记在下方台账；只用公有领域 / CC 协议 / 用户自建模型。

## 目录

```text
assets3d/
├── models/        # GLB 文件（内置库）
└── manifests/     # 每个模型一个 <中文模型名>.json
```

## manifest 格式（v1 + 向后兼容扩展）

### v1 必选/原有字段（保持不变）

```json
{
  "model_id": "gear_train_2stage",
  "nodes": {
    "gear_1": { "label": "主动齿轮", "kp_id": "kp-gear-ratio" },
    "gear_2": { "label": "从动齿轮", "kp_id": "kp-gear-ratio" }
  },
  "motions": [
    { "type": "rotate", "node": "gear_1", "axis": "z", "rpm": 60 },
    { "type": "rotate", "node": "gear_2", "axis": "z", "rpm": -20, "driven_by": "gear_1" }
  ],
  "explode": { "direction": "x", "distance": 0.5 },
  "assembly_steps": ["housing", "shaft", "gear_1", "gear_2", "cover"]
}
```

### 扩展字段（全部**可选**，旧 manifest 原样可用）

查看器只读这些字段，缺失时按默认值处理；`AssemblyManifestEditor` 编辑时会原样保留不认识的字段，
因此新旧 manifest 可以混存（后端 `manifest` 本来就是 `dict` 原样存取，不涉及表结构变更）。

来源与许可**不再写进每个 manifest**，统一登记在本文件下方的台账里（一处维护，避免模型文件里
重复长篇字符串）。

| 字段 | 类型 | 作用 | 缺失时行为 |
|---|---|---|---|
| `dimensions_mm` | `[x, y, z]` | CAD 原始外形尺寸（毫米），用于运动学毫米→场景换算与数据核对；**查看器不据此缩放 GLB**（GLB 在转换时已归一化） | 运动学换算回退到 `scale_to_unit`，再回退到 1/最大边 |
| `scale_to_unit` | number | 兼容字段：毫米 × 该值 = 场景单位；当前等于 `1 / max(dimensions_mm)` | 由 `dimensions_mm` 推算 |
| `explode.mode` | `radial` / `axis` / `custom` | 爆炸方式 | 有 `direction` 按 `axis`，否则 `radial` |
| `explode.nodes` | `{node: {direction:[x,y,z], distance?}}` | `custom` 模式逐零件方向；`[0,0,0]` = 该件不散开 | 缺失的零件按径向处理并提示 |
| `motions[].parent` | string | 公转载体节点（行星轮随行星架转） | 只自转 |
| `motions[].orbit` | `{node, axis?, rpm?, center?}` | `parent` 的显式写法，可指定圆心 | 只自转 |
| `motions[].scale` | number | 与 `rpm` 相乘的方向/比例系数 | 等价于 1 |

**单位约定**：GLB 在转换阶段已把最大边归一到 1.0 场景单位；`dimensions_mm` 是原始毫米尺寸，用于运动学换算与核对，不是查看器的缩放指令。
查看器始终按归一化显示（真实比例模式已移除），相机取景、爆炸距离、关节坐标都在归一化空间里。

## 转换器用法

```bash
python3 -m venv .venv
.venv/bin/pip install cadquery-ocp trimesh numpy

# 单文件
.venv/bin/python scripts/step_to_glb.py Assembly.STEP -o /tmp/out --model-id gear_train
# 目录批量（递归）
.venv/bin/python scripts/step_to_glb.py /path/to/cad -o assets3d/models --tolerance 0.2
```

输出 `<out>/<model_id>.glb` + `<out>/<model_id>.json`（入库时把 manifest 改为本目录
的中文模型名，如 `对心曲柄滑块机构.json`），并在终端打印零件表
（零件名 / 节点名 / 三角面 / 体积 / 是否成功）。失败文件会单独报错并以返回码 2 结束。

## 来源与许可台账

| model_id | 来源 | 许可 | 备注 |
|---|---|---|---|
| crank_slider | 用户提供 SolidWorks 装配体另存 STL（曲柄滑块机构.zip） | 用户自建模型 | 4 零件 / 548 面 / 830×201×30 mm；零件名取自同包 SLDPRT 文件名 |
| double_crank | 用户提供 SolidWorks 装配体另存 STL（双曲柄机构.zip） | 用户自建模型 | 4 零件 / 888 面 / 87×139×15 mm；同上 |
| spur_helical_gears | 用户提供 SolidWorks 装配体导出 STEP（直齿轮与斜齿轮.zip） | 用户自建模型 | 4 零件 / 29,522 面 / 289×168×96.6 mm；实为圆柱齿轮 + 圆锥齿轮，无斜齿轮 |
| spur_gear_train | 用户提供 SolidWorks 装配体导出 IGES（直齿轮.zip → Montaj.IGS） | 用户自建模型 | 21 零件 / 258,374 面 / 232.5×174.6×160.3 mm；零件名为土耳其语原文，label 已译中。三根齿轮轴均沿 Y 向，啮合发生在 XZ 平面：15t↔45t 中心距 0.3231 vs 节圆半径和 0.3226、45t↔30t 0.4043 vs 0.4032（场景单位），源装配本来就是正确的两级啮合。**该资产已由用户删除，仅 GLB 存档** |
| double_crank_primitive | 按机构学尺寸参数化生成 | 自建 | 4 构件 / 机架 300 mm + 两曲柄各 170 mm（最短杆）+ 连杆 300 mm；平行四边形双曲柄（s+l=p+q 临界），**无 GLB** |

> 单零件资产（轴承、单个齿轮）与展示效果不佳的资产已按用户要求删除，不再恢复。
> 当前只保留 6 个机构资产（见文末清单）；已删除资产的 GLB 若仍有保留价值，
> 仅作为源文件存档，不进入数据库、不参与检索与演示。

## 参数化图元（primitive）——第二种模型来源

manifest 里带 `primitive` 字段时**不需要 GLB**，几何由前端 `web/src/three/primitiveModel.ts`
程序化生成，查看器已有的零件清单 / 爆炸 / 装配 / 取景逻辑一行不改。适合四杆机构、齿轮系、
轴承、螺纹连接这类标准件式结构：模型从 MB 级二进制变成 KB 级 JSON，且尺寸、杆长、
铰链位置全是显式参数。

图元类型：`box / cylinder / tube / channel / screw / bearing / profile / assembly`；
`profile.points` 传一组二维点即可（渐开线齿廓可按 r=rb/cos t、θ=tan t−t 生成）。

**运动不是拍转速，是按几何约束实时求解**：`kinematics` 是一张平面约束图——
`bodies`（哪些构件在动、哪个是机架）+ `points`（各构件销孔在装配坐标里的 mm 位置）+
`constraints`（revolute / prismatic / distance / gear / belt / screw / cam / fixed）+
`drivers`（angle rpm 或 linear mm/s）。求解器在 `web/src/three/kinematics.ts`，
未知量是每个非机架构件相对建模位姿的 `(dx, dy, dθ)`，用解析雅可比 + LM 阻尼的
增量 Newton 逐帧求解；上一帧的解做初值（并用前几帧外推），机构会沿同一条装配分支
连续走，不靠“离建模位姿最近”选交点。**新增机构只写 JSON，不改代码**。

`points` 一律是**装配坐标、毫米**；驱动角 0 就是 manifest 画出的建模姿态。约束图
当前是平面（XY、绕 Z 转），空间机构仍走声明式 `motions`。转速 `rpm` 只决定播放快慢。

实测（Node 侧 3600 个驱动角 × 现有约束图 manifest 对比独立闭式解 + Chromium 侧逐个资产
播放/爆炸）：位置最大差 6.1e-14 场景单位，非奇异样本角度最大差 5.7e-13 rad，
残差 9.7e-15，同名铰点最大错开 9.1e-12 mm；平行四边形在 120°/300° 的改变点因
两圆相切、双精度条件数极端，角度参考差 1.0e-10 rad（位置仍 8.5e-15）。
细节与已知限制见 `docx/DECISIONS.md`。

## 资产清单（2026-11-26 终态，6 个）

同一类机构只保留一件：`曲柄摇杆机构（拼装式）` 与 `曲柄摇杆机构` 重复，前者已删除
（连带 GLB、媒体记录、manifest）。目录归属见「分类目录」一节。

| 名称 | 目录 | 零件 | 几何来源 | 运动 |
|---|---|---:|---|---|
| 对心曲柄滑块机构 | 平面四杆机构 | 4 | GLB（SolidWorks→STL） | 约束图 40 rpm |
| 双曲柄机构 | 平面四杆机构 | 4 | GLB（STL） | 约束图 30 rpm |
| 平行四边形机构 | 平面四杆机构 | 4 | 参数化图元（KB 级 JSON） | 约束图 30 rpm |
| 曲柄摇杆机构 | 平面四杆机构 | 4 | GLB（SolidWorks→STEP） | 约束图 25 rpm |
| 圆柱齿轮与锥齿轮传动 | 齿轮传动 | 4 | GLB（SolidWorks→STEP） | 声明式 motions |
| 行星齿轮机构 | 齿轮系和减速器 | 10 | GLB（SolidWorks→STEP） | 声明式 motions，i=3 |

## 分类目录（`mm_asset_category`）

```
常用机构      凸轮机构 / 平面四杆机构
支撑零部件    滑动轴承 / 轴
机械传动      带传动 / 蜗杆传动 / 螺旋传动 / 链传动 / 齿轮传动 / 齿轮系和减速器
```

目录是数据（表 + `app/services/asset_catalog.py` 的 `CATEGORY_TREE` 播种），
没有资产的目录也保留，方便先建目录后补模型。

转换脚本：`scripts/step_to_glb.py`（STEP/IGES → GLB）、`scripts/merge_glb_parts.py`
（把 CAD 里拆成多个 solid 的同一刚体焊成一个节点）、`scripts/rebase_glb_origins.py`
（把每个回转件的节点原点重定到自己的回转轴上——旋转是绕节点自身原点发生的，
原点不在轴上会让零件绕错误中心甩）。

**运动脚本说明**：4 个四杆/滑块资产（`crank_slider` / `double_crank` /
`double_crank_primitive` / `crank_rocker`）的 `motions` 为空数组，运动由 `kinematics`
约束图实时求解；铰链位置从源几何中截面销孔实测（GLB）或由 primitive 的 position 推导。
齿轮资产（`spur_helical_gears` / `planetary_gear`）用 `motions`：锥齿轮是轴交 90° 的
空间机构，行星轮系需要行星架项，都不适合当前平面约束图。
不要给四杆资产再补 `motions`，两套运动会互相覆盖。

**格式边界**：本机无 SolidWorks，`.SLDPRT` / `.SLDASM` / `.SLDDRW` 等专有格式需先另存为
STEP / IGES / STL 再转换。
