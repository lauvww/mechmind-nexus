#!/usr/bin/env python
"""STEP / IGES / STL → GLB 批量转换（命令行入口）。

真正的转换实现在 ``server/app/services/assets3d/converter.py``——教师上传时
由 API 调用同一份代码，这里只是批量/离线的命令行包装（见
``docx/DECISIONS.md`` 的 Server / Scripts 职责边界）。本脚本不复制任何
几何解析、单位换算或 GLB 导出算法。

用法：

    .venv/bin/python scripts/ops/step_to_glb.py 输入文件或目录 -o 输出目录
    .venv/bin/python scripts/ops/step_to_glb.py Assembly.STEP -o /tmp/out
    .venv/bin/python scripts/ops/step_to_glb.py /path/to/cad -o assets3d/models --tolerance 0.02

依赖（装在项目根 ``.venv``）：``cadquery-ocp trimesh numpy``
"""

from __future__ import annotations

import argparse
import sys
import unicodedata
from pathlib import Path

PROJ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJ / "server"))

from app.services.assets3d.converter import (  # noqa: E402
    DEFAULT_ANGULAR_TOLERANCE,
    DEFAULT_TOLERANCE_MM,
    SUPPORTED_SUFFIXES,
    CadUnavailable,
    convert_file,
    model_id_from,
)


def _width(text: str) -> int:
    """终端显示宽度（中文按 2 列）。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


def _format_volume(value: float | None) -> str:
    if not value:
        return "—"
    return f"{value:,.0f}"


def print_table(manifest: dict, stats: dict) -> None:
    """打印零件表：零件名 / 节点名 / 三角面 / 体积 / 状态。"""
    nodes = manifest["nodes"]
    rows: list[list[str]] = []
    for node_name, info in nodes.items():
        rows.append([
            (info.get("label") or "（无名称）")[:44],
            node_name,
            stats.get("triangles_by_node", {}).get(node_name, ""),
            stats.get("volume_by_node", {}).get(node_name, ""),
            "失败" if node_name in stats.get("failed", []) else "OK",
        ])

    header = ["零件名", "节点名", "三角面", "体积 mm³", "状态"]
    widths = [max(_width(row[i]) for row in rows + [header]) for i in range(len(header))]
    print("  " + "  ".join(_pad(header[i], widths[i]) for i in range(len(header))))
    print("  " + "  ".join("-" * widths[i] for i in range(len(header))))
    for row in rows:
        print("  " + "  ".join(_pad(row[i], widths[i]) for i in range(len(header))))


def collect_inputs(source: Path, recursive: bool) -> list[Path]:
    if source.is_file():
        return [source]
    if not source.is_dir():
        raise SystemExit(f"输入不存在：{source}")
    iterator = source.rglob("*") if recursive else source.glob("*")
    return sorted(p for p in iterator if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="STEP/IGES/STL → GLB + manifest（无头转换）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("input", help="STEP/STP/IGES/IGS/STL 文件，或包含它们的目录")
    parser.add_argument("-o", "--out", default="assets3d/models", help="输出目录")
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE_MM,
                        help="网格线性精度（模型单位，STEP 为 mm；越小越精细）")
    parser.add_argument("--angular-tolerance", type=float, default=DEFAULT_ANGULAR_TOLERANCE,
                        help="法线夹角精度（弧度）")
    parser.add_argument("--model-id", default=None, help="单文件时覆盖模型 id")
    parser.add_argument("--names", default=None,
                        help="STL 零件中文名，逗号分隔，按面数降序对应")
    parser.add_argument("--no-recursive", action="store_true", help="目录输入不递归")
    args = parser.parse_args()

    source = Path(args.input).expanduser()
    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    files = collect_inputs(source, not args.no_recursive)
    if not files:
        print(f"没有找到 CAD 文件：{source}", file=sys.stderr)
        return 2

    names = [name.strip() for name in args.names.split(",")] if args.names else None
    failures = 0
    for path in files:
        print(f"\n=== {path.name} ===")
        try:
            manifest, stats = convert_file(
                path,
                out_dir,
                tolerance=args.tolerance,
                angular=args.angular_tolerance,
                model_id=(args.model_id or model_id_from(path.name)) if len(files) == 1 else None,
                names=names,
            )
        except CadUnavailable as exc:
            print(f"  {exc}", file=sys.stderr)
            return 3
        except Exception as exc:  # noqa: BLE001 - 单文件失败不中断批量
            print(f"  转换失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            failures += 1
            continue

        print_table(manifest, stats)
        for warning in stats.get("warnings", []):
            print(f"  ! {warning}")
        print(f"  GLB {stats['glb_bytes'] / 1048576:.2f} MB / {stats['elapsed']}s")
        print(f"  → {out_dir / (stats['model_id'] + '.glb')}")
        print(f"  → {out_dir / (stats['model_id'] + '.json')}")

    if failures:
        print(f"\n{failures} 个文件转换失败。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())