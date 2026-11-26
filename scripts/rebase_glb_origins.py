"""GLB 预处理：旋转 + 把节点原点重定到回转轴上。

为什么需要：
1. 旋转——CAD 里机构平面可能是 XZ（绕 Y 转），而求解器是 XY 平面（绕 Z 转），
   横向翻 90° 既能对上平面，也让模型"立起来"而不是躺平/侧挂。
2. 重定原点——查看器的旋转是 ``node.quaternion`` 绕**节点自身原点**发生的。
   齿轮、行星架这类零件若原点不在回转轴上，转起来就绕着错误的地方甩。

用法：
  python scripts/rebase_glb_origins.py in.glb out.glb --rotate-x -90 --axis z \
      [--force holder=-0.4155,0.4117 ...]

``--force NODE=X,Y`` 用于外形不对称、但必须绕机构轴转的零件（行星架）。
"""
import argparse
import sys

import numpy as np
import trimesh


def rot_x(deg):
    t = np.radians(deg)
    c, s = np.cos(t), np.sin(t)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], dtype=float)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('src')
    ap.add_argument('dst')
    ap.add_argument('--axis', default='y', help='回转轴；只在该轴的垂直平面内重定原点')
    ap.add_argument('--rotate-x', type=float, default=0.0,
                    help='先绕世界 X 轴旋转多少度（例如 -90 把 XZ 平面机构立到 XY）')
    ap.add_argument('--force', action='append', default=[], metavar='NODE=X,Y',
                    help='强制某节点的原点（外形不对称但必须绕轴转的零件）')
    args = ap.parse_args()

    axis = 'xyz'.index(args.axis.lower())
    forced = {}
    for item in args.force:
        name, _, pair = item.partition('=')
        x, _, y = pair.partition(',')
        forced[name] = (float(x), float(y))

    R = rot_x(args.rotate_x)
    scene = trimesh.load(args.src, force='scene')
    graph = scene.graph
    unknown = set(forced) - set(scene.geometry)
    if unknown:
        print(f'--force 指定的节点不存在：{", ".join(sorted(unknown))}', file=sys.stderr)
        return 2
    out = trimesh.Scene()

    print(f'{"节点":<18}{"原点(场景单位)":>36}   尺寸')
    for name in list(scene.geometry):
        m, _ = graph.get(name, frame_from='world')
        geo = scene.geometry[name].copy()
        geo.apply_transform(m)                    # 到世界坐标
        if args.rotate_x:
            geo.vertices = geo.vertices @ R.T     # 世界坐标下旋转
        lo, hi = geo.bounds
        centre = (lo + hi) / 2
        centre[axis] = 0.0
        if name in forced:
            other = [i for i in range(3) if i != axis]
            centre[other[0]], centre[other[1]] = forced[name]
        # 平移顶点时必须**原地改一个副本的顶点数组**，不能 `trimesh.Trimesh(vertices, faces)` 重建：
        # 重建出来的网格没有 visual，导出后 GLB 的 materials 整块丢失，所有 primitive 变成
        # 无材质 → GLTFLoader 复用同一个 DefaultMaterial → 点一个零件全部高亮（实测踩过）。
        geo = geo.copy()
        geo.vertices = geo.vertices - centre
        _ = geo.vertex_normals
        if hasattr(geo.visual, 'uv') and geo.visual.uv is not None:
            geo.visual.uv = None
        T = np.eye(4)
        T[:3, 3] = centre
        out.add_geometry(geo, geom_name=name, node_name=name, transform=T)
        size = np.round(hi - lo, 3)
        print(f'{name:<18}({centre[0]:8.4f},{centre[1]:8.4f},{centre[2]:8.4f})   {size}')

    out.export(args.dst)
    print(f'\n→ {args.dst}')
    print('提示：旋转/重定原点会改变包围盒轴序，manifest 的 dimensions_mm 必须按最终 GLB 重新量测。')
    return 0


if __name__ == '__main__':
    sys.exit(main())