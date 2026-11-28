"""机理智枢：3D 资产 Manifest 的生成与写出。

Manifest 是运行时数据契约（``assets3d/manifests`` 与 ``Asset3D.manifest``），
前端按 ``nodes`` / ``motions`` / ``explode`` / ``assembly_steps`` 读取。
这里集中生成逻辑，CAD 转换器和后续批量工具共用同一套字段与排序规则。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol, Sequence


class _ManifestPart(Protocol):
    """生成 Manifest 所需的最小零件视图（CAD 的 Part 与网格零件都满足）。"""

    node_name: str
    label: str
    bbox: tuple[float, float, float, float, float, float]


def infer_explode_axis(parts: Sequence[_ManifestPart], dimensions_mm: tuple[float, float, float]) -> int:
    """推断爆炸轴。

    优先用**零件中心分布最分散**的轴：齿轮系、轴系这类装配，零件沿装配轴排开，
    而径向直径往往比装配长度更大（直齿轮系就是这样）。
    零件数 < 2 或三轴跨度相同（对称装配）时，退回整体包围盒长边。
    """
    if len(parts) >= 2:
        spreads = []
        for axis in range(3):
            centers = [(p.bbox[axis] + p.bbox[axis + 3]) / 2 for p in parts]
            spreads.append(max(centers) - min(centers))
        best = max(range(3), key=lambda i: spreads[i])
        ordered = sorted(spreads, reverse=True)
        # 跨度差别 < 5% 视为分不出（对称装配），退回包围盒长边。
        if ordered[0] > 1e-6 and (ordered[0] - ordered[1]) <= ordered[0] * 0.05:
            return max(range(3), key=lambda i: float(dimensions_mm[i]))
        return best
    return max(range(3), key=lambda i: float(dimensions_mm[i]))


def build_manifest(
    model_id: str,
    parts: Sequence[_ManifestPart],
    dimensions_mm: tuple[float, float, float],
    scale_to_unit: float,
    *,
    explode_mode: str | None = "axis",
    explode_distance: float = 0.55,
) -> dict:
    """生成 manifest，字段顺序固定便于 diff。

    来源/许可登记在 ``assets3d/README.md`` 的台账里，转换器不再往每个 manifest
    里写工具名、三角面数、耗时这类一次性信息。
    """
    long_axis = infer_explode_axis(parts, dimensions_mm)
    axis_letter = "xyz"[long_axis]

    nodes: dict[str, dict] = {}
    for part in parts:
        nodes[part.node_name] = {"label": part.label}

    # 沿长轴排序：从一端到另一端
    ordered = sorted(
        parts,
        key=lambda p: ((p.bbox[long_axis] + p.bbox[long_axis + 3]) / 2, p.node_name),
    )

    explode: dict[str, Any] = {}
    if explode_mode:
        explode["mode"] = explode_mode
    explode["direction"] = axis_letter
    explode["distance"] = explode_distance

    return {
        "dimensions_mm": [round(v, 2) for v in dimensions_mm],
        "scale_to_unit": round(scale_to_unit, 6),
        "nodes": nodes,
        "motions": [],
        "explode": explode,
        "assembly_steps": [p.node_name for p in ordered],
    }


def write_manifest(path: Path, manifest: dict) -> None:
    """写出 Manifest（UTF-8、固定缩进、末尾换行）。"""
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


__all__ = ["build_manifest", "infer_explode_axis", "write_manifest"]