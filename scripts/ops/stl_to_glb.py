#!/usr/bin/env python
"""STL → GLB + manifest（命令行入口）。

真正的转换实现在 ``server/app/services/assets3d/converter.py``：
教师上传 STL 时由 API 调用同一份代码，这里只做参数解析与结果打印，
不复制几何解析、顶点焊接、连通体拆分、归一化或 GLB 导出算法。

用法：

    .venv/bin/python scripts/ops/stl_to_glb.py 模型.stl -o /tmp/out --model-id crank
    .venv/bin/python scripts/ops/stl_to_glb.py 模型.stl -o /tmp/out --model-id crank \\
        --names "曲柄,连杆,机架与导轨,滑块"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJ / "server"))

from app.services.assets3d.converter import (  # noqa: E402
    STL_SUFFIXES,
    CadUnavailable,
    convert_stl_file,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="STL → GLB + manifest")
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--out", type=Path, required=True)
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--name", default=None, help="模型显示名（中文，仅提示用）")
    parser.add_argument(
        "--names",
        default=None,
        help="零件中文名，逗号分隔，按面数降序对应；如 '曲柄,连杆,机架与导轨,滑块'",
    )
    args = parser.parse_args()

    if args.source.suffix.lower() not in STL_SUFFIXES:
        print(f"只支持 {sorted(STL_SUFFIXES)}，收到 {args.source.suffix}", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    names = [name.strip() for name in args.names.split(",")] if args.names else None
    try:
        manifest, stats = convert_stl_file(
            args.source, args.out, model_id=args.model_id, names=names
        )
    except CadUnavailable as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except Exception as exc:  # noqa: BLE001 - 命令行入口把失败原因原样告诉操作者
        print(f"转换失败 {args.source.name}: {exc}", file=sys.stderr)
        return 2

    print(
        f"→ {args.out / (stats['model_id'] + '.glb')}  "
        f"{stats['glb_bytes'] / 1024 / 1024:.2f} MB | 零件 {stats['parts']} "
        f"| 三角面 {stats['triangles']:,} | 包围盒 {manifest['dimensions_mm']} mm"
    )
    for warning in stats.get("warnings", []):
        print(f"! {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())