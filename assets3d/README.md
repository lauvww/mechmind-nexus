# assets3d — 三维模型库

## 规则

1. **只放 GLB（终态）**。STEP/IGES/STL 源文件不放这里：教师上传走 `POST /assets3d/convert` 由服务端转换；批量转换用 `scripts/ops/step_to_glb.py`（OCP + trimesh，不依赖 FreeCAD）。
2. **节点命名即挂载点**：GLB 节点用语义化蛇形名（`gear_1`、`shaft`、`housing`），热点、爆炸、运动全部挂节点名，不用索引号。
3. **大小**：单模型 ≤ 5 MB，库总量 ≤ 50 MB。
4. **每个模型必须配 manifest**（`manifests/<中文模型名>.json`），没有 manifest 的 GLB 不入库。
5. manifest 只描述几何与运动，不记来源、许可、书名等元数据。

## 目录

```text
assets3d/
├── models/        # GLB 文件，按 mm_asset_category 的目录分类存放
└── manifests/     # 每个模型一个 <中文模型名>.json
```

## manifest 格式

### 必选字段

```json
{
  "nodes": {
    "gear_1": { "label": "主动齿轮" },
    "gear_2": { "label": "从动齿轮" }
  },
  "motions": [
    { "type": "rotate", "node": "gear_1", "axis": "z", "rpm": 60 },
    { "type": "rotate", "node": "gear_2", "axis": "z", "rpm": -20, "driven_by": "gear_1" }
  ],
  "explode": { "direction": "x", "distance": 0.5 },
  "assembly_steps": ["housing", "shaft", "gear_1", "gear_2", "cover"]
}
```

### 可选字段

后端按 `dict` 原样存取，编辑器保留不认识的字段，缺失按默认值处理。

| 字段 | 类型 | 作用 | 缺失时 |
|---|---|---|---|
| `dimensions_mm` | `[x, y, z]` | CAD 原始外形尺寸（毫米），用于运动学毫米→场景换算 | 运动学无法换算，报错 |
| `explode.mode` | `radial` / `axis` / `custom` | 爆炸方式 | 有 `direction` 按 `axis`，否则 `radial` |
| `explode.nodes` | `{node: {direction, distance?}}` | `custom` 逐零件方向，`[0,0,0]` = 不散开 | 按径向处理 |
| `motions[].parent` | string | 公转载体节点（行星轮随行星架转） | 只自转 |
| `motions[].orbit` | `{node, axis?, rpm?, center?}` | `parent` 的显式写法 | 只自转 |
| `motions[].scale` | number | 与 `rpm` 相乘的比例系数 | 1 |

**单位**：GLB 转换时已把最大边归一到 1.0 场景单位；`dimensions_mm` 只用于运动学换算，不是缩放指令。相机、爆炸距离、关节坐标都在归一化空间。

## 转换器

转换能力在 `server/app/services/assets3d/converter.py`（OCP + trimesh，已列入
`server/requirements.txt`，延迟导入）。两条入口：

- **教师上传**：`POST /api/v1/mechmind/assets3d/convert`，返回 `media.media_uuid` 与
  `manifest`，前端直接填入编辑器。
- **批量转换**：

```bash
# 单文件
.venv/bin/python scripts/ops/step_to_glb.py Assembly.STEP -o /tmp/out
# 目录批量（递归）
.venv/bin/python scripts/ops/step_to_glb.py /path/to/cad -o assets3d/models --tolerance 0.2
```

输出 `<模型名>.glb` + `<模型名>.json`，终端打印零件表（零件名/节点名/三角面/体积/成功与否）。有零件失败时返回码 2。

配套脚本：

- `scripts/dev/assets3d/merge_glb_parts.py` — 把 CAD 里拆成多个 solid 的同一刚体焊成一个节点
- `scripts/dev/assets3d/rebase_glb_origins.py` — 把回转件的节点原点重定到自己的回转轴上（旋转绕节点原点发生，原点不在轴上会让零件绕错中心甩）

本机无 SolidWorks，`.SLDPRT` / `.SLDASM` / `.SLDDRW` 需先另存为 STEP / IGES / STL。

## 参数化图元（primitive）

manifest 带 `primitive` 字段时不需要 GLB，几何由 `web/src/three/primitiveModel.ts` 程序化生成，零件清单/爆炸/装配/取景逻辑不变。适合四杆机构、齿轮系、轴承、螺纹连接这类标准件式结构。

图元类型：`box / cylinder / tube / channel / screw / bearing / profile / assembly`。

## 运动：约束图

`kinematics` 是一张平面约束图，运动由几何约束实时求解，不是拍转速：

- `bodies` — 参与运动构件，指定机架
- `points` — 各构件销孔在**装配坐标、毫米**下的位置
- `constraints` — `revolute / prismatic / distance / gear / belt / screw / cam / fixed`
- `drivers` — `angle`（rpm）或 `linear`（mm/s）

求解器在 `web/src/three/kinematics.ts`，未知量是每个非机架构件相对建模位姿的 `(dx, dy, dθ)`，解析雅可比 + LM 阻尼的增量 Newton 逐帧求解，上一帧解作初值。**新增机构只写 JSON，不改代码。**

约束图当前是平面（XY、绕 Z 转）；空间机构（锥齿轮、行星轮系）仍用声明式 `motions`。`rpm` 只决定播放快慢。

四杆/滑块资产 `motions` 为空数组，运动全由 `kinematics` 求解——**不要再补 `motions`，两套运动会互相覆盖**。

## 资产清单

| 名称 | 目录 | 零件 | 运动 |
|---|---|---:|---|
| 对心曲柄滑块机构 | 平面四杆机构 | 4 | 约束图 40 rpm |
| 双曲柄机构 | 平面四杆机构 | 4 | 约束图 30 rpm |
| 平行四边形机构 | 平面四杆机构 | 4 | 约束图 30 rpm |
| 曲柄摇杆机构 | 平面四杆机构 | 4 | 约束图 25 rpm |
| 圆柱齿轮与锥齿轮传动 | 齿轮传动 | 4 | 声明式 motions |
| 行星齿轮机构 | 齿轮系和减速器 | 10 | 声明式 motions，i=3 |

## 分类目录

分类是数据（`mm_asset_category` 表，由 `app/services/assets3d/catalog.py` 的 `CATEGORY_TREE` 播种），没有资产的目录也保留：

```
常用机构      凸轮机构 / 平面四杆机构
支撑零部件    滑动轴承 / 轴
机械传动      带传动 / 蜗杆传动 / 螺旋传动 / 链传动 / 齿轮传动 / 齿轮系和减速器
```
