"""把 GLB 里同一零件的多个实体合并成一个节点（按给定分组）。

STEP 里一个零件常被拆成多个 solid（如连杆 + 销钉、两个轴承座），
而运动学要求「一个刚体一个节点」。这里按显式分组把实体焊在一起：
顶点全部转到世界坐标后合并，节点变换置零（几何即装配位）。

用法：
  python scripts/merge_glb_parts.py <in.glb> <out.glb> <config.json>

config.json:
  {"groups": [{"name": "frame", "nodes": ["part1_a", "part1_b"]}, ...]}
  未列进任何 group 的节点会原样保留（作为独立节点）。
"""
import json
import sys

import numpy as np
import trimesh


def normalised(mesh):
    """补顶点法线、去掉 UV。

    three.js 0.171 对缺 NORMAL 的 GLB 不做兜底（见 DECISIONS 已知限制），
    trimesh 导出时只有在缓存里已有法线才写 NORMAL，所以这里显式触发一次计算；
    UV 对纯色教学模型没意义，去掉可省体积。
    """
    mesh = mesh.copy()
    _ = mesh.vertex_normals
    if hasattr(mesh.visual, 'uv'):
        mesh.visual.uv = None
    return mesh


def world_geometry(scene, graph, name):
    m, _ = graph.get(name, frame_from='world')
    geo = scene.geometry[name].copy()
    geo.apply_transform(m)
    return geo


def main(argv):
    if len(argv) != 4:
        print(__doc__)
        return 2
    src, dst, cfg_path = argv[1], argv[2], argv[3]
    cfg = json.load(open(cfg_path, encoding='utf-8'))
    scene = trimesh.load(src, force='scene')
    graph = scene.graph
    all_nodes = list(scene.geometry)

    grouped = set()
    for g in cfg['groups']:
        grouped.update(g['nodes'])
    unknown = grouped - set(all_nodes)
    if unknown:
        raise SystemExit(f'config 里的节点在 GLB 中不存在：{sorted(unknown)}')
    expected = sum(len(g['nodes']) for g in cfg['groups'])
    if expected != len(grouped):
        raise SystemExit('同一节点不能出现在多个 group 中')

    out = trimesh.Scene()
    report = []
    for g in cfg['groups']:
        geos = [world_geometry(scene, graph, n) for n in g['nodes']]
        merged = trimesh.util.concatenate(geos) if len(geos) > 1 else geos[0]
        merged = normalised(merged)
        out.add_geometry(merged, geom_name=g['name'], node_name=g['name'])
        report.append((g['name'], len(g['nodes']), len(merged.faces),
                       np.round(merged.bounds[1] - merged.bounds[0], 3)))
    for n in all_nodes:
        if n in grouped:
            continue
        geo = normalised(world_geometry(scene, graph, n))
        out.add_geometry(geo, geom_name=n, node_name=n)
        report.append((n, 1, len(geo.faces), np.round(geo.bounds[1] - geo.bounds[0], 3)))

    out.export(dst)
    print(f'{"节点":<16}{"源实体":>6}{"面数":>8}  尺寸')
    for name, n, faces, size in report:
        print(f'{name:<16}{n:>6}{faces:>8}  {size}')
    print(f'\n→ {dst}  节点 {len(report)} 个')
    print('提示：合并后的节点原点是世界原点；若要绕自身轴线转动，必须再跑 rebase_glb_origins.py。')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))