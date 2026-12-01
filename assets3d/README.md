# assets3d — 三维模型库

## 规则

1. **只放 GLB（终态）**。STEP/IGES/STL 源文件不放这里，服务端也不做转换——在三维建模软件里导出 GLB 后上传。运行时不引入 CAD 内核。
2. **节点命名即挂载点**：GLB 节点用语义化稳定名（中文或蛇形名，如 `gear_1`、`shaft`、`housing`），热点、爆炸、运动全部挂节点名，不用索引号。
3. **大小**：单模型 ≤ 50 MB（与媒体上传上限一致）；库总量按磁盘规划，不做全局硬限制。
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

**`assembly_steps` 必须覆盖 `nodes` 里的每个零件**：装配演示是「点一步、一个零件从爆炸位
回原位」，没列进来的零件会一直停在爆炸位置——动画跑到「全部零件已装配完成」时，机型却是散的。
装载时若检测到有零件没被覆盖，查看器会在状态栏告警并列出名字。

### 可选字段

后端按 `dict` 原样存取，编辑器保留不认识的字段，缺失按默认值处理。

| 字段 | 类型 | 作用 | 缺失时 |
|---|---|---|---|
| `dimensions_mm` | `[x, y, z]` | CAD 原始外形尺寸（毫米），用于运动学毫米→场景换算 | 运动学无法换算，报错 |
| `explode.mode` | `radial` / `axis` / `custom` / `stack` | 爆炸方式 | 有 `direction` 按 `axis`，否则 `radial` |
| `explode.nodes` | `{node: {direction, distance?}}` | `custom` 逐零件/逐组方向，`[0,0,0]` = 不散开 | 按径向处理 |
| `explode.order` | string[] | `stack` 从外到内的顺序；缺省取装配步骤逆序 | 按装配步骤逆序 |
| `explode.gap` | number | `stack` 相邻层间隙（模型长边倍数） | 0.08 |
| `explode.stagger` / `staggerStep` | Vec3 / number | `stack` 左右错位方向与步长 | 不错位 |
| `groups` | `{组名: [节点名]}` | 零件树分组；同组零件一起爆炸、一起装配 | 平铺展示 |
| `motions[].parent` | string | 公转载体节点（行星轮随行星架转） | 只自转 |
| `motions[].orbit` | `{node, axis?, rpm?, center?}` | `parent` 的显式写法 | 只自转 |
| `motions[].scale` | number | 与 `rpm` 相乘的比例系数 | 1 |
| `motions[].type: translate` | `axis` + `profile` + `rpm` | 沿轴平移；`profile` 是覆盖一个周期的位移采样（毫米），`rpm` 表示每分钟走几个周期 | 缺少 `profile` 时不播放并告警 |
| `motions[].type: path` | `path` + `speed` + `direction?` | 节点下的每个连通分量沿闭环路径移动并转向；`speed` 为场景单位/秒 | 少于 3 个路径点时不播放并告警 |

查看器自带三张基准面（X/Y/Z，过包围盒中心）与基于它们的剖切，**不需要在 manifest 里声明**：
剖切按包围盒自动定位，换资产时复位。

**单位**：**导出前**在建模软件里把最大边缩放到 1.0 场景单位（前端不做归一化，只把根节点 scale 置 1）；`dimensions_mm` 只用于运动学换算，不是缩放指令。相机、爆炸距离、关节坐标都在归一化空间。

## 从 CAD 到 GLB（在建模软件里做，服务端不参与）

服务端只收 GLB，不做任何 CAD 转换。导出时注意三件事，否则运动学会算错：

1. **一个刚体一个节点**：同一零件在 CAD 里被拆成多个 solid 时，导出前合并，否则求解器会把它当成两个构件。
2. **回转件的节点原点落在自身回转轴上**：旋转绕节点原点发生，原点不在轴上零件会绕错中心甩。
3. **单位与朝向**：导出时把最大边缩放到 1.0（服务端与前端都不再缩放），`dimensions_mm` 只用于运动学换算；保持 Y 轴朝上即可。

导出后按上面的规则命名节点，再手写 `manifests/<中文模型名>.json`（见下节字段表）。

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
| 深沟球轴承 6308 | 滚动轴承 | 4 | 内圈 30 rpm，保持架/钢球 10 rpm |
| 双列角接触球轴承 BR5210 | 滚动轴承 | 4（钢球组 40） | 内圈 30 rpm，钢球/保持架 10 rpm |
| 双列调心滚子轴承 | 滚动轴承 | 4（滚动体组 36、保持架 2） | 内圈 20 rpm，滚动体/保持架 10 rpm |
| 圆柱滚子轴承 | 滚动轴承 | 4 | 内圈 30 rpm，保持架/滚子 10 rpm |
| 推力滚子轴承 81222 | 滚动轴承 | 25（滚子组 22） | 下滚道圈 30 rpm，保持架与滚子 10 rpm |
| 推力球轴承 | 滚动轴承 | 4（钢球组 18） | 轴圈 30 rpm，钢球/保持架 10 rpm |
| 滚针轴承 | 滚动轴承 | 3 | 内圈 30 rpm，滚针 10 rpm |
| 角接触球轴承 | 滚动轴承 | 3 | 内圈 30 rpm，钢球 10 rpm |
| 调心球轴承 | 滚动轴承 | 3 | 内圈 30 rpm，钢球 10 rpm |
| 机械密封 | 密封 | 17 | 静态 |
| 滑动轴承 | 滑动轴承 | 6 | 静态 |
| 轴承座 | 轴承座 | 6 | 静态 |
| 轴 | 轴 | 1 | 静态 |
| 齿轮液压泵 | 液压元件 | 9 | 齿轮 30 rpm，紧固件分组 |
| 减速器 | 齿轮系和减速器 | 30 | 33 齿 30 / 34 齿 −29.1 / 99 齿 10 rpm |
| 蜗轮蜗杆传动 | 蜗杆传动 | 4 | 蜗杆 30 rpm，蜗轮/轴 −1 rpm（单头，30:1） |
| 顶针凸轮 | 凸轮机构 | 4 | 凸轮 20 rpm，从动杆按实际接触轮廓平移 |
| 滚子凸轮机构 | 凸轮机构 | 7 | 凸轮 20 rpm，从动件按实测升程曲线平移 |
| 螺旋传动滑动滑块 | 螺旋传动 | 3 | 静态 |
| 链传动 | 链传动 | 7 | 双链轮 20 rpm，链节沿闭环路径运动 |
| 同步带与同步带轮 | 带传动 | 3 | 大轮 20 / 小轮 56.88 rpm，同步带沿闭环路径运动 |

## 资产恢复

`seed.json` 记录 27 个资产所属课程/知识点/目录与源 GLB；换库后用
`scripts/ops/import_assets.py --dry-run` 预演、`--apply` 导入，已存在同名资产跳过。

## 分类目录

分类是数据（`mm_asset_category` 表，由 `app/services/assets3d/catalog.py` 的 `CATEGORY_TREE` 播种），没有资产的目录也保留：

```
常用机构      凸轮机构 / 平面四杆机构
支撑零部件    滑动轴承 / 轴 / 滚动轴承 / 轴承座 / 密封 / 液压元件
机械传动      带传动 / 蜗杆传动 / 螺旋传动 / 链传动 / 齿轮传动 / 齿轮系和减速器
```
