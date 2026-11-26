#!/usr/bin/env python
"""二进制/ASCII STL → GLB + manifest v1（供前端 Asset3DViewer 使用）。

与 ``step_to_glb.py`` 的分工：那个脚本走 OpenCASCADE XCAF，拿 PRODUCT 名与
装配层级，只吃 STEP/IGES；本脚本处理 SolidWorks「另存为 STL」导出的三角网格
（没有零件树、没有名字，一个文件就是一整团三角形）。

实现要点（2026-11-25 本机实测）：

* trimesh 读 STL，自动识别 ASCII/binary；``merge_vertices()`` 先把 SolidWorks
  导出时拆开的顶点焊接回去（否则每个三角形各自独立，拆不出零件）；
  ``split(only_watertight=False)`` 按连通体拆成独立节点，对应装配体里的零件。
* 用 trimesh Scene 导出 GLB：顶点按索引共享（不逐三角形复制），零件各自带
  PBR 材质便于区分，与 ``step_to_glb.py`` 的 GLB 结构一致。
* 几何按零件自身包围盒中心居中，装配位置写节点矩阵——查看器绕节点原点旋转，
  零件绕自己的中心转，而不是绕模型中心甩。
* 包围盒最大边归一化到 1.0；原始毫米尺寸写 manifest 的 ``dimensions_mm``
  与 ``scale_to_unit``，查看器可据此按真实比例显示。

零件名：STL 不携带零件名。``--names`` 按面数降序给出中文名（如
"曲柄,连杆,机架与导轨,滑块"），节点名清洗成蛇形；不给则用 part_N。

依赖：项目根 ``.venv``（已含 trimesh / numpy）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import numpy as np
import trimesh
from trimesh.visual.material import PBRMaterial

CAD_SUFFIXES = {".stl"}
TRIANGLE_LIMIT = 150_000

# 与 step_to_glb.py 同一组配色，零件在查看器里可区分
PALETTE = [
    (0.62, 0.65, 0.70), (0.80, 0.45, 0.30), (0.35, 0.60, 0.75),
    (0.55, 0.72, 0.45), (0.78, 0.68, 0.35), (0.65, 0.50, 0.72),
    (0.45, 0.70, 0.65), (0.85, 0.55, 0.55),
]


def snake(name: str) -> str:
    """零件名清洗成蛇形节点名（与 step_to_glb.py 同一套规则）。"""
    s = re.sub(r"[^\w\s-]", " ", name.lower())
    s = re.sub(r"[\s-]+", "_", s).strip("_")
    return s or "part"


def _unique(name: str, used: set[str]) -> str:
    """同名零件追加 ``_2`` / ``_3``，保证 GLB 节点名唯一。

    从姊妹脚本 ``step_to_glb.py`` 移植。原来没有这一步：``--names`` 给的多个名字
    清洗后撞车时（如「轴 1」「轴-1」「轴.1」都是 ``轴_1``），trimesh 的
    ``scene.add_geometry`` 用同一 node_name 加三次、后者覆盖前者——脚本报告
    "零件 3"，GLB 里只剩 1 个节点，前端 ``getObjectByName`` 只返回第一个，
    零件清单/爆炸/装配全部对不上，而 manifest 毫不知情。
    """
    if name not in used:
        used.add(name)
        return name
    index = 2
    while f"{name}_{index}" in used:
        index += 1
    result = f"{name}_{index}"
    used.add(result)
    return result


def convert(src: Path, out_dir: Path, model_id: str,
            names: list[str] | None = None, display: str | None = None) -> Path:
    mesh = trimesh.load_mesh(str(src), force="mesh", process=False)
    if isinstance(mesh, trimesh.Scene):
        mesh = mesh.dump(concatenate=True)
    print(f"  读入 {src.name}: {len(mesh.faces):,} 三角面 / {len(mesh.vertices):,} 顶点")

    # SolidWorks 导出的 STL 每个三角面带独立顶点，先焊接重合顶点才能拆零件
    mesh.merge_vertices()
    print(f"  顶点焊接后: {len(mesh.vertices):,} 顶点")

    bodies = mesh.split(only_watertight=False) or [mesh]
    bodies = sorted(bodies, key=lambda b: -len(b.faces))
    print(f"  连通体拆分: {len(bodies)} 个零件")

    used: set[str] = set()
    node_names: list[str] = []
    labels: list[str] = []
    for i in range(len(bodies)):
        if names and i < len(names):
            raw = names[i].strip()
            if raw:
                node_names.append(_unique(snake(raw), used))
                labels.append(raw)
                continue
        # 对不上的用默认名，并保留告警：差一个就整体退回默认名会丢掉用户给的 all 名字
        if names and i == len(names):
            print(f"  ⚠ --names 给了 {len(names)} 个但拆出 {len(bodies)} 个零件，其余用默认名")
        node_names.append(_unique(f"part_{i + 1}", used))
        labels.append(f"零件 {i + 1}")

    # 归一化：整体包围盒最大边 → 1.0
    all_v = np.vstack([b.vertices for b in bodies])
    lo, hi = all_v.min(0), all_v.max(0)
    size = float((hi - lo).max()) or 1.0
    model_center = (hi + lo) / 2

    scene = trimesh.Scene()
    scene.graph.update(frame_to=model_id, frame_from="world")
    parts = []
    for index, (body, node) in enumerate(zip(bodies, node_names)):
        blo, bhi = body.vertices.min(0), body.vertices.max(0)
        bctr = (bhi + blo) / 2
        local = (body.vertices - bctr) / size

        # 节点矩阵：把零件放回世界位置（相对模型中心，已归一化）
        transform = np.eye(4)
        transform[:3, 3] = (bctr - model_center) / size

        m = trimesh.Trimesh(vertices=local, faces=np.asarray(body.faces), process=False)
        m.fix_normals()
        # 必须真的访问一次 vertex_normals：trimesh 只在被访问时才计算并缓存顶点法线，
        # 而 GLB 导出器据此决定是否写 NORMAL accessor。只调 fix_normals()（它只修正
        # 三角面绕序）导出的 GLB 只有 POSITION——three.js 0.171 的 GLTFLoader 没有
        # computeVertexNormals 兜底，缺法线的 mesh 着色会不对，且与库内 STEP 派生资产不一致。
        _ = m.vertex_normals
        color = PALETTE[index % len(PALETTE)]
        m.visual = trimesh.visual.TextureVisuals(
            material=PBRMaterial(
                name=f"mat_{node}",
                baseColorFactor=[color[0], color[1], color[2], 1.0],
                metallicFactor=0.35,
                roughnessFactor=0.55,
                doubleSided=False,
            )
        )
        scene.add_geometry(m, geom_name=node, node_name=node,
                           parent_node_name=model_id, transform=transform)
        parts.append((node, labels[index], len(body.faces)))
        print(f"    {node}: {len(body.faces):,} 面  位置"
              f"[{transform[0,3]:.3f},{transform[1,3]:.3f},{transform[2,3]:.3f}]")

    glb = out_dir / f"{model_id}.glb"
    glb.write_bytes(scene.export(file_type="glb"))

    total = sum(p[2] for p in parts)
    if total > TRIANGLE_LIMIT:
        print(f"  ⚠ 三角面 {total:,} 超过 {TRIANGLE_LIMIT:,}")

    dims = [round(float(x), 3) for x in (hi - lo)]
    manifest = {
        "model_id": model_id,
        "dimensions_mm": dims,
        "scale_to_unit": round(1.0 / size, 6),
        "nodes": {nm: {"label": lb, "kp_id": None} for nm, lb, _ in parts},
        "motions": [],
        "explode": {"direction": "x", "distance": 0.5},
        "assembly_steps": [nm for nm, _, _ in parts],
    }
    mf = out_dir / f"{model_id}.json"
    mf.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  → {glb.name}  {glb.stat().st_size/1024/1024:.2f} MB | 零件 {len(parts)} "
          f"| 三角面 {total:,} | 包围盒 {dims} mm")
    return glb


def main() -> int:
    ap = argparse.ArgumentParser(description="STL → GLB + manifest")
    ap.add_argument("source", type=Path)
    ap.add_argument("-o", "--out", type=Path, required=True)
    ap.add_argument("--model-id", required=True)
    ap.add_argument("--name", default=None, help="模型显示名（中文）")
    ap.add_argument("--names", default=None,
                    help="零件中文名，逗号分隔，按面数降序对应；如 '曲柄,连杆,机架与导轨,滑块'")
    a = ap.parse_args()

    if a.source.suffix.lower() not in CAD_SUFFIXES:
        print(f"只支持 {CAD_SUFFIXES}，收到 {a.source.suffix}", file=sys.stderr)
        return 2
    a.out.mkdir(parents=True, exist_ok=True)
    names = [n.strip() for n in a.names.split(",")] if a.names else None
    try:
        convert(a.source, a.out, a.model_id, names, a.name)
    except Exception as exc:
        print(f"转换失败 {a.source.name}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
