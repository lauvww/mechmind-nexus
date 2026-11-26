#!/usr/bin/env python
"""STEP / IGES → GLB 批量转换（离线一次性工具，不进运行时）。

用途：把 SolidWorks / CATIA / UG 导出的 STEP(AP203/AP214) 或 IGES 装配体
转成 GLB + manifest v1，供前端 ``Asset3DViewer`` 使用。

依赖（装在项目根 ``.venv``，与服务端/向量检索共用同一环境；CAD 转换只在构建期跑，不进服务进程）：

    python3 -m venv .venv
    .venv/bin/pip install cadquery-ocp trimesh numpy

用法：

    .venv/bin/python scripts/step_to_glb.py 输入文件或目录 -o 输出目录

    # 单文件，自定义 id
    ... step_to_glb.py Assembly.STEP -o /tmp/out --model-id gear_train

    # 目录批量（默认递归），调高精度（0.02mm）
    ... step_to_glb.py /path/to/cad -o assets3d/models --tolerance 0.02

实现要点（均为 2026-11-17 本机实测）：

* 用 ``STEPCAFControl_Reader`` / ``IGESCAFControl_Reader`` 读 XCAF 文档，
  才能拿到 ``PRODUCT`` 名与装配层级；``STEPControl_Reader`` 只能拿几何。
* 每个装配组件按其 SOLID 拆成独立节点，节点名清洗成蛇形；
  原始名在转换日志中保留，manifest 只写清洗后的节点名与中文 label。
* 三角化按 FACE 逐个进行：``BRep_Tool.Triangulation_s(face, loc)``
  （``BRep_Tool.Triangulation`` 在 OCP 绑定里不存在）。
* 每个 FACE 单独计算法线，平面保持棱角、回转面平滑，不会出现整机"塑料感"。
* 模型包围盒最大边归一化到 1.0；原始毫米尺寸写入 manifest 的
  ``dimensions_mm`` / ``scale_to_unit``，用于运动学换算与数据核对（查看器只做归一化显示）。

输出：

    <out>/<model_id>.glb
    <out>/<model_id>.json

失败会逐个文件报告原因，返回码 2；不静默跳过。
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import traceback
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

# 三角面告警阈值：超过后 GLB 体积与首屏时间都会明显变差
TRIANGLE_WARN = 150_000
# 默认线性网格精度（mm）。0.1mm 对 300mm 级零件足够，三角面数约 3 万。
DEFAULT_TOLERANCE_MM = 0.1
# 法线夹角精度（弧度）
DEFAULT_ANGULAR_TOLERANCE = 0.35

CAD_SUFFIXES = {".step", ".stp", ".iges", ".igs"}

# 没有颜色的 CAD 文件按零件序号取色：低饱和金属色，避免"一片灰"
PALETTE = [
    (0.72, 0.75, 0.79),
    (0.80, 0.62, 0.42),
    (0.55, 0.68, 0.78),
    (0.74, 0.55, 0.55),
    (0.62, 0.72, 0.58),
    (0.66, 0.63, 0.76),
    (0.78, 0.74, 0.60),
    (0.58, 0.66, 0.68),
]


# ---------------------------------------------------------------------------
# 依赖检查（延迟导入，--help 不要求装 OCP）
# ---------------------------------------------------------------------------


def _import_cad():
    """导入 OCP / numpy / trimesh，缺失时给出可执行的安装提示。"""
    try:
        import numpy as np
        import trimesh
        from OCP.Bnd import Bnd_Box
        from OCP.BRep import BRep_Tool
        from OCP.BRepBndLib import BRepBndLib
        from OCP.BRepGProp import BRepGProp
        from OCP.BRep import BRep_Builder
        from OCP.BRepMesh import BRepMesh_IncrementalMesh
        from OCP.GProp import GProp_GProps
        from OCP.IGESCAFControl import IGESCAFControl_Reader
        from OCP.Quantity import Quantity_Color
        from OCP.STEPCAFControl import STEPCAFControl_Reader
        from OCP.TCollection import TCollection_ExtendedString
        from OCP.TDataStd import TDataStd_Name
        from OCP.TDF import TDF_Label, TDF_Tool
        from OCP.TDocStd import TDocStd_Document
        from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopLoc import TopLoc_Location
        from OCP.TopoDS import TopoDS, TopoDS_Compound
        from OCP.XCAFApp import XCAFApp_Application
        from OCP.XCAFDoc import (
            XCAFDoc_ColorTool,
            XCAFDoc_ColorType,
            XCAFDoc_DocumentTool,
        )
        from OCP.collections import Sequence_TDF_Label
    except ImportError as exc:  # pragma: no cover - 环境问题
        print(
            "缺少 CAD 依赖：%s\n"
            "本脚本需要项目根 .venv 里的 cadquery-ocp：\n"
            "  python3 -m venv .venv\n"
            "  .venv/bin/pip install cadquery-ocp trimesh numpy\n"
            "然后用该解释器运行本脚本。" % exc,
            file=sys.stderr,
        )
        raise SystemExit(3) from exc

    return {
        "np": np,
        "trimesh": trimesh,
        "Bnd_Box": Bnd_Box,
        "BRep_Builder": BRep_Builder,
        "BRep_Tool": BRep_Tool,
        "BRepBndLib": BRepBndLib,
        "BRepGProp": BRepGProp,
        "BRepMesh_IncrementalMesh": BRepMesh_IncrementalMesh,
        "GProp_GProps": GProp_GProps,
        "IGESCAFControl_Reader": IGESCAFControl_Reader,
        "Quantity_Color": Quantity_Color,
        "STEPCAFControl_Reader": STEPCAFControl_Reader,
        "TCollection_ExtendedString": TCollection_ExtendedString,
        "TDataStd_Name": TDataStd_Name,
        "TDF_Label": TDF_Label,
        "TDF_Tool": TDF_Tool,
        "TDocStd_Document": TDocStd_Document,
        "TopAbs_FACE": TopAbs_FACE,
        "TopAbs_REVERSED": TopAbs_REVERSED,
        "TopAbs_SOLID": TopAbs_SOLID,
        "TopExp_Explorer": TopExp_Explorer,
        "TopLoc_Location": TopLoc_Location,
        "TopoDS": TopoDS,
        "TopoDS_Compound": TopoDS_Compound,
        "XCAFApp_Application": XCAFApp_Application,
        "XCAFDoc_ColorTool": XCAFDoc_ColorTool,
        "XCAFDoc_ColorType": XCAFDoc_ColorType,
        "XCAFDoc_DocumentTool": XCAFDoc_DocumentTool,
        "Sequence_TDF_Label": Sequence_TDF_Label,
    }


# ---------------------------------------------------------------------------
# 名称清洗
# ---------------------------------------------------------------------------

# 名称里常见的"标准/系列"噪声段。只用于挑主名，不删除原始名。
_NOISE_WORDS = {
    "iso", "am", "am1", "am2", "din", "ansi", "jis", "gb", "afbma",
    "full", "de", "nc", "metric", "module", "standard",
}


def _ascii(text: str) -> str:
    """去掉变音符号并转 ASCII（``gövde`` → ``govde``，``直齿轮`` 保留中文）。"""
    normalized = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return stripped


def sanitize_name(raw: str, fallback: str) -> str:
    """把 CAD 里的产品名转成合法、短、语义化的蛇形节点名。

    例：
        ``spur gear_iso_ISO - Spur gear 4M 40T 20PA 30FW ---S40C...``
        → ``spur_gear_40t``

    规则（确定性，无随机）：
    1. 截掉 ``---...`` 之后的型号串；
    2. 用 ``_`` 分段，取第一段作为"主名"（通常就是零件类名），
       主名里的 ``ISO / AM1 / AFBMA`` 等标准号丢弃；
    3. 从剩余描述里取**齿数**（``40T`` / ``48GT``）或第一个带单位数字；
    4. 主名最多 3 个词，整体不超过 40 字符；中文原样保留。
    """
    text = _ascii(raw or "").strip()
    if not text:
        return fallback

    # 1. 型号串：SolidWorks Toolbox 用 --- 分隔
    text = text.split("---")[0]
    # 2. 去掉 "ISO - " 之类残留；统一分隔符
    segments = [seg for seg in re.split(r"[_\s]+", text) if seg]
    if not segments:
        return fallback

    # 主名段：原名的第一段（含空格）优先
    head_part = re.split(r"[_]", text, maxsplit=1)[0]
    head_words = [w for w in re.split(r"[\s\-]+", head_part) if w]
    head_words = [w for w in head_words if w.lower() not in _NOISE_WORDS][:3]

    # 齿数 / 关键数字：在完整描述里找 40T、48GT、22PT
    numbers: list[str] = []
    for match in re.finditer(r"(\d{1,3})\s*g?t\b", text.lower()):
        numbers.append(f"{match.group(1)}t")
        break
    if not numbers:
        for match in re.finditer(r"\b(\d{1,3})\s*[a-z]{1,2}\b", text.lower()):
            token = match.group(0).replace(" ", "")
            if token.split(match.group(1))[-1] in {"m", "mm", "kg"}:
                numbers.append(token)
                break
    if not numbers:
        for segment in segments[1:]:
            if re.fullmatch(r"\d{1,4}", segment) and segment not in head_words:
                numbers.append(segment)
                break

    words = head_words + numbers
    name = "_".join(words).lower()
    name = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "_", name)
    name = re.sub(r"_+", "_", name).strip("_")
    if not name:
        return fallback
    if name[0].isdigit():
        name = f"part_{name}"
    return name[:40].strip("_") or fallback


def _unique(name: str, used: set[str]) -> str:
    """同名零件追加 ``_2`` / ``_3``，保证 GLB 节点名唯一。"""
    if name not in used:
        used.add(name)
        return name
    index = 2
    while f"{name}_{index}" in used:
        index += 1
    result = f"{name}_{index}"
    used.add(result)
    return result


def model_id_from(filename: str) -> str:
    """文件名 → 合法 model_id（蛇形，允许中文）。"""
    stem = Path(filename).stem
    value = sanitize_name(stem, "model")
    # sanitize_name 会截数字，这里只要合法化，不丢信息
    value = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "_", _ascii(stem).lower()).strip("_")
    if not value:
        return "model"
    if value[0].isdigit():
        value = f"model_{value}"
    return value[:48]


# ---------------------------------------------------------------------------
# CAD 读取
# ---------------------------------------------------------------------------


@dataclass
class Part:
    """一个装配零件（对应 GLB 的一个节点）。"""

    shape: object
    raw_name: str = ""
    label: str = ""
    node_name: str = ""
    color: tuple[float, float, float] | None = None
    triangles: int = 0
    faces: int = 0
    volume_mm3: float | None = None
    bbox: tuple[float, float, float, float, float, float] = (0, 0, 0, 0, 0, 0)
    error: str = ""
    extra: dict = field(default_factory=dict)
    # 未定位形状（几何在零件自身坐标系）+ 实例变换：同款零件可以共享同一份网格，
    # 实例的平移/旋转写到 GLB 节点矩阵上，不烘进顶点
    local_shape: object = None
    placement: object = None


class CadReader:
    """STEP / IGES 统一读取器，产出 Part 列表（保留装配层级）。"""

    def __init__(self, deps: dict) -> None:
        self.d = deps

    # -- 名称 ---------------------------------------------------------------

    def _name(self, label) -> str:
        attr = self.d["TDataStd_Name"]()
        try:
            if label.FindAttribute(self.d["TDataStd_Name"].GetID_s(), attr):
                return attr.Get().ToExtString()
        except Exception:  # noqa: BLE001 - 名称是尽力而为
            return ""
        return ""

    def _resolve_ref_name(self, label, depth: int = 0) -> str:
        """IGES 的自由形状名是 ``=>[0:1:1:2]`` 形式的标签引用，需解引用。"""
        name = self._name(label)
        if name.startswith("=>[") and depth < 5:
            child = self.d["TDF_Label"]()
            try:
                self.d["TDF_Tool"].Label_s(label.Data(), name[3:-1], child, False)
            except Exception:  # noqa: BLE001
                return name
            if not child.IsNull():
                return self._resolve_ref_name(child, depth + 1) or name
        return name

    # -- 颜色 ---------------------------------------------------------------

    def _color(self, color_tool, *labels) -> tuple[float, float, float] | None:
        Quantity_Color = self.d["Quantity_Color"]
        types = [
            self.d["XCAFDoc_ColorType"].XCAFDoc_ColorSurf,
            self.d["XCAFDoc_ColorType"].XCAFDoc_ColorGen,
        ]
        for label in labels:
            if label is None:
                continue
            for color_type in types:
                color = Quantity_Color()
                try:
                    if self.d["XCAFDoc_ColorTool"].GetColor_s(label, color_type, color):
                        return (
                            round(color.Red(), 4),
                            round(color.Green(), 4),
                            round(color.Blue(), 4),
                        )
                except Exception:  # noqa: BLE001
                    continue
        return None

    # -- 装配变换 -----------------------------------------------------------

    def _local_loc(self, shape_tool, label):
        """组件标签自身的局部变换（IGES 的 loc 挂在 shape 上，STEP 同理）。"""
        try:
            shape = shape_tool.GetShape_s(label)
        except Exception:  # noqa: BLE001 - 不是形状标签就没有变换
            return None
        if shape is None or shape.IsNull():
            return None
        location = shape.Location()
        return None if location.IsIdentity() else location

    def _compose_loc(self, shape_tool, label, parent_loc):
        """把 label 的局部变换叠到 parent_loc 上；任何一级为空则返回另一级。"""
        local = self._local_loc(shape_tool, label)
        if parent_loc is None:
            return local
        if local is None:
            return parent_loc
        return parent_loc.Multiplied(local)

    # -- 读取 ---------------------------------------------------------------

    def read(self, path: Path) -> tuple[list[Part], dict]:
        """读取单个文件，返回 (parts, meta)。失败抛异常，由调用方报告。"""
        d = self.d
        suffix = path.suffix.lower()
        app = d["XCAFApp_Application"].GetApplication_s()
        doc = d["TDocStd_Document"](d["TCollection_ExtendedString"]("doc"))
        app.NewDocument(d["TCollection_ExtendedString"]("MDTV-XCAF"), doc)

        if suffix in {".iges", ".igs"}:
            reader = d["IGESCAFControl_Reader"]()
            reader.SetNameMode(True)
            reader.SetColorMode(True)
        else:
            reader = d["STEPCAFControl_Reader"]()
            reader.SetNameMode(True)
            reader.SetColorMode(True)

        status = reader.ReadFile(str(path))
        # IFSelect_RetDone 的字符串形式随绑定版本不同，统一用 Transfer 判断
        if not reader.Transfer(doc):
            raise RuntimeError(f"文件读取或转换失败（{status}）")

        shape_tool = d["XCAFDoc_DocumentTool"].ShapeTool_s(doc.Main())
        color_tool = d["XCAFDoc_DocumentTool"].ColorTool_s(doc.Main())
        free = d["Sequence_TDF_Label"]()
        shape_tool.GetFreeShapes(free)
        if free.Length() == 0:
            raise RuntimeError("文件中没有可用的形状（可能全是曲面/线框）")

        parts: list[Part] = []
        for index in range(1, free.Length() + 1):
            self._walk(shape_tool, color_tool, free.Value(index), parts, None, 0)

        parts = self._merge_anonymous_parts(parts, path)
        if not parts:
            raise RuntimeError("未拆分出任何零件")

        meta = {
            "format": "STEP" if suffix in {".step", ".stp"} else "IGES",
            "file": path.name,
            "root_count": free.Length(),
            "free_shape_names": [self._resolve_ref_name(free.Value(i)) for i in range(1, free.Length() + 1)],
        }
        return parts, meta

    # 自由形状没有产品名时的占位名（IGES 单零件文件常见：129 个 FACE）
    _GENERIC_NAME = re.compile(
        r"^(face|faces|shell|shells|edge|edges|wire|wires|vertex|vertices|compound|solid|solid \d*)$",
        re.IGNORECASE,
    )

    def _merge_anonymous_parts(self, parts: list[Part], path: Path) -> list[Part]:
        """把「按面拆散、没有产品名」的自由形状合并成一个零件。

        IGES 单零件文件（如 SolidWorks 导出的 ``spur gear_am30.IGS``）会把
        129 个曲面作为 129 个自由形状返回，名字全是 ``FACE``。若照原样输出，
        查看器的零件清单会变成 129 行无意义条目，爆炸视图也会碎成一地。
        判定：匿名形状占比 > 60% 时合并为一个 compound 零件，名字取文件名。
        """
        if len(parts) <= 1:
            return parts
        anonymous = [p for p in parts if not p.raw_name.strip() or self._GENERIC_NAME.match(p.raw_name.strip())]
        if len(anonymous) < max(2, len(parts) * 0.6):
            return parts

        d = self.d
        builder = d["BRep_Builder"]()
        compound = d["TopoDS_Compound"]()
        builder.MakeCompound(compound)
        for part in parts:
            try:
                builder.Add(compound, part.shape)
            except Exception:  # noqa: BLE001 - 个别坏形状跳过
                continue
        merged = Part(shape=compound, raw_name=path.stem, label=path.stem, color=None)
        merged.extra["merged_shapes"] = len(parts)
        print(
            f"  ℹ {path.name}：{len(parts)} 个匿名自由形状（无产品名）已合并为 1 个零件",
            file=sys.stderr,
        )
        return [merged]

    def _walk(
        self,
        shape_tool,
        color_tool,
        label,
        parts,
        instance_label,
        depth: int,
        parent_loc=None,
    ):
        """递归展开 XCAF 装配树，叶子组件 → Part。

        ``parent_loc`` 是父级实例的累积变换。XCAF 里零件几何是"未定位"的，
        实例的平移/旋转挂在组件标签的 shape.Location() 上；不把这一层带下去，
        所有零件都会被放回原点（实测 4 个齿轮的 X 平移全变成 0）。
        """
        d = self.d

        if shape_tool.IsReference_s(label):
            referred = d["TDF_Label"]()
            shape_tool.GetReferredShape_s(label, referred)
            # 实例名（如 NAUO1）没有意义，优先用被引用零件的 PRODUCT 名
            self._walk(
                shape_tool,
                color_tool,
                referred,
                parts,
                label,
                depth + 1,
                self._compose_loc(shape_tool, label, parent_loc),
            )
            return

        if shape_tool.IsAssembly_s(label):
            components = d["Sequence_TDF_Label"]()
            shape_tool.GetComponents_s(label, components)
            composed = self._compose_loc(shape_tool, label, parent_loc)
            for index in range(1, components.Length() + 1):
                self._walk(
                    shape_tool,
                    color_tool,
                    components.Value(index),
                    parts,
                    None,
                    depth + 1,
                    composed,
                )
            return

        shape = shape_tool.GetShape_s(label)
        if shape is None or shape.IsNull():
            return
        # 零件几何保留在自身坐标系（local_shape），实例变换单独记到 placement：
        # 同款零件（8 个 kol、2 个轴承）才能共享同一份网格，GLB 不因实例变多而膨胀。
        # 组件的实例变换已由 parent_loc 累积；shape 自身的 location 是"被引用件"
        # 的定义位置，剥离后必须补回到 placement，否则会丢一次变换。
        own_loc = shape.Location()
        local_shape = shape if own_loc.IsIdentity() else shape.Located(d["TopLoc_Location"]())
        if own_loc.IsIdentity():
            full_loc = parent_loc
        else:
            full_loc = parent_loc.Multiplied(own_loc) if parent_loc is not None else own_loc
        world_shape = local_shape if full_loc is None else local_shape.Moved(full_loc)

        raw_name = self._resolve_ref_name(label) or (
            self._resolve_ref_name(instance_label) if instance_label is not None else ""
        )
        color = self._color(color_tool, instance_label, label)

        # 一个组件内可能有多个 SOLID（STEP 常见：一个 PRODUCT 里多个实体）
        solids: list[object] = []
        explorer = d["TopExp_Explorer"](local_shape, d["TopAbs_SOLID"])
        while explorer.More():
            solids.append(explorer.Current())
            explorer.Next()

        if len(solids) <= 1:
            parts.append(
                Part(
                    shape=world_shape,
                    raw_name=raw_name,
                    color=color,
                    local_shape=local_shape,
                    placement=full_loc,
                )
            )
            return

        # 多实体：每个 SOLID 同样保留"自身坐标系 + 同一实例变换"，共享逻辑不变
        for index, solid in enumerate(solids, start=1):
            parts.append(
                Part(
                    shape=solid if full_loc is None else solid.Moved(full_loc),
                    raw_name=raw_name,
                    color=color,
                    extra={"solid_index": index},
                    local_shape=solid,
                    placement=full_loc,
                )
            )


# ---------------------------------------------------------------------------
# 网格化
# ---------------------------------------------------------------------------


def bbox_of(deps: dict, shape) -> tuple[float, float, float, float, float, float]:
    # Add_s 用控制点/曲面极值近似，斜齿轮这类回转+斜齿形状会算大到 2.3 倍；
    # AddOptimal_s 按真实几何求极值（实测与三角化顶点一致）
    box = deps["Bnd_Box"]()
    deps["BRepBndLib"].AddOptimal_s(shape, box, False, False)
    return (
        box.GetXMin(), box.GetYMin(), box.GetZMin(),
        box.GetXMax(), box.GetYMax(), box.GetZMax(),
    )


def volume_of(deps: dict, shape) -> float | None:
    """实体体积；壳/曲面（IGES 常见）没有封闭体积，返回 None 而不是负值。"""
    explorer = deps["TopExp_Explorer"](shape, deps["TopAbs_SOLID"])
    if not explorer.More():
        return None
    props = deps["GProp_GProps"]()
    deps["BRepGProp"].VolumeProperties_s(shape, props)
    value = float(props.Mass())
    return value if value > 0 else None


def mesh_part(deps: dict, part: Part, tolerance: float, angular: float) -> None:
    """把一个 CAD 形状三角化成 numpy 顶点/三角面，按 FACE 计算法线。

    顶点 / 三角面用**零件自身坐标系**（``part.local_shape``）；实例的平移/旋转
    留给 GLB 节点矩阵（``part.placement``），这样同款零件能共享一份网格。
    """
    np = deps["np"]
    d = deps
    shape = part.local_shape if part.local_shape is not None else part.shape
    d["BRepMesh_IncrementalMesh"](shape, tolerance, False, angular, True)

    verts: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    offset = 0
    face_count = 0

    explorer = d["TopExp_Explorer"](shape, d["TopAbs_FACE"])
    while explorer.More():
        face = d["TopoDS"].Face(explorer.Current())
        face_count += 1
        location = d["TopLoc_Location"]()
        triangulation = d["BRep_Tool"].Triangulation_s(face, location)
        if triangulation is None:
            explorer.Next()
            continue

        transform = location.Transformation()
        reversed_face = face.Orientation() == d["TopAbs_REVERSED"]
        count = triangulation.NbNodes()
        face_verts = np.empty((count, 3), dtype=np.float64)
        for i in range(1, count + 1):
            point = triangulation.Node(i).Transformed(transform)
            face_verts[i - 1] = (point.X(), point.Y(), point.Z())

        tri_count = triangulation.NbTriangles()
        face_faces = np.empty((tri_count, 3), dtype=np.int64)
        for i in range(1, tri_count + 1):
            a, b, c = triangulation.Triangle(i).Get()
            if reversed_face:
                b, c = c, b
            face_faces[i - 1] = (a - 1, b - 1, c - 1)

        # 每个 FACE 内平滑法线：平面 → 同一个法线；回转面 → 环向平滑
        p0 = face_verts[face_faces[:, 0]]
        p1 = face_verts[face_faces[:, 1]]
        p2 = face_verts[face_faces[:, 2]]
        cross = np.cross(p1 - p0, p2 - p0)
        face_normals = np.zeros((count, 3), dtype=np.float64)
        for k in range(3):
            np.add.at(face_normals, face_faces[:, k], cross)
        length = np.linalg.norm(face_normals, axis=1, keepdims=True)
        face_normals = np.divide(face_normals, length, out=np.zeros_like(face_normals), where=length > 1e-12)

        verts.extend(map(tuple, face_verts))
        normals.extend(map(tuple, face_normals))
        faces.extend((int(a) + offset, int(b) + offset, int(c) + offset) for a, b, c in face_faces)
        offset += count
        explorer.Next()

    part.faces = face_count
    part.triangles = len(faces)
    part.bbox = bbox_of(deps, part.shape)
    part.volume_mm3 = volume_of(deps, part.shape)
    part.extra["vertices"] = np.asarray(verts, dtype=np.float64)
    part.extra["normals"] = np.asarray(normals, dtype=np.float64)
    part.extra["faces"] = np.asarray(faces, dtype=np.int64)


# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------


def infer_explode_axis(parts: list[Part], dimensions_mm: tuple[float, float, float]) -> int:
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
    parts: list[Part],
    dimensions_mm: tuple[float, float, float],
    scale_to_unit: float,
) -> dict:
    """生成 manifest，字段顺序固定便于 diff。

    来源/许可登记在 ``assets3d/README.md`` 的台账里，转换器不再往每个 manifest
    里写工具名、三角面数、耗时这类一次性信息。
    """
    long_axis = infer_explode_axis(parts, dimensions_mm)
    axis_letter = "xyz"[long_axis]

    nodes: dict[str, dict] = {}
    for part in parts:
        nodes[part.node_name] = {"label": part.label, "kp_id": None}

    # 沿长轴排序：从一端到另一端
    ordered = sorted(
        parts,
        key=lambda p: ((p.bbox[long_axis] + p.bbox[long_axis + 3]) / 2, p.node_name),
    )

    return {
        "model_id": model_id,
        "dimensions_mm": [round(v, 2) for v in dimensions_mm],
        "scale_to_unit": round(scale_to_unit, 6),
        "nodes": nodes,
        "motions": [],
        "explode": {
            "mode": "axis",
            "direction": axis_letter,
            "distance": 0.55,
        },
        "assembly_steps": [p.node_name for p in ordered],
    }


# ---------------------------------------------------------------------------
# GLB 输出
# ---------------------------------------------------------------------------


def write_glb(
    deps: dict,
    parts: list[Part],
    out_path: Path,
    model_id: str,
    scale: float,
) -> None:
    """把零件写成一个带层级的 GLB：root → 每个零件一个节点。"""
    np = deps["np"]
    trimesh = deps["trimesh"]
    from trimesh.visual.material import PBRMaterial

    scene = trimesh.Scene()
    scene.graph.update(frame_to=model_id, frame_from="world")

    for index, part in enumerate(parts):
        vertices = part.extra["vertices"]
        normals = part.extra["normals"]
        faces = part.extra["faces"]
        if len(faces) == 0:
            continue

        # 几何以零件自身包围盒中心为原点；节点矩阵 = 实例变换 × 中心平移，
        # 于是节点位置仍是零件的世界位置（径向爆炸 / 运动轴心都正确），
        # 而几何留在零件坐标系里——同款零件共用同一份顶点，GLB 不会成倍膨胀
        low = vertices.min(axis=0)
        high = vertices.max(axis=0)
        center = (low + high) / 2.0
        local = (vertices - center) * scale

        rotation = np.eye(3)
        translation = center * scale
        if part.placement is not None:
            trsf = part.placement.Transformation()
            rotation = np.array(
                [[trsf.Value(row, col) for col in range(1, 4)] for row in range(1, 4)],
                dtype=np.float64,
            )
            instance_t = np.array([trsf.Value(row, 4) for row in range(1, 4)], dtype=np.float64)
            translation = (rotation @ center + instance_t) * scale

        transform = np.eye(4)
        transform[:3, :3] = rotation
        transform[:3, 3] = translation

        mesh = trimesh.Trimesh(
            vertices=local,
            faces=faces,
            vertex_normals=normals,
            process=False,
        )
        color = part.color or PALETTE[index % len(PALETTE)]
        material = PBRMaterial(
            name=f"mat_{part.node_name}",
            baseColorFactor=[color[0], color[1], color[2], 1.0],
            metallicFactor=0.35,
            roughnessFactor=0.55,
            doubleSided=False,
        )
        mesh.visual = trimesh.visual.TextureVisuals(material=material)

        scene.add_geometry(
            mesh,
            geom_name=part.node_name,
            node_name=part.node_name,
            parent_node_name=model_id,
            transform=transform,
        )

    blob = scene.export(file_type="glb")
    out_path.write_bytes(blob)


# ---------------------------------------------------------------------------
# 单个文件转换
# ---------------------------------------------------------------------------


def convert_one(
    deps: dict,
    reader: CadReader,
    path: Path,
    out_dir: Path,
    tolerance: float,
    angular: float,
    model_id: str | None,
) -> tuple[dict, dict]:
    """转换一个文件，返回 (manifest, 统计)。异常向上抛。"""
    started = time.time()
    parts, meta = reader.read(path)
    t_read = time.time() - started

    used: set[str] = set()
    for index, part in enumerate(parts, start=1):
        fallback = f"part_{index:03d}"
        cleaned = sanitize_name(part.raw_name, fallback) if part.raw_name else fallback
        if part.extra.get("solid_index"):
            cleaned = f"{cleaned}_{part.extra['solid_index']}"
        part.node_name = _unique(cleaned, used)
        # label：原始名去掉型号串尾巴，便于界面显示；拿不到名字就留空
        label = part.raw_name.split("---")[0].strip() if part.raw_name else ""
        part.label = re.sub(r"\s+", " ", label)[:120]

    mid = model_id or model_id_from(path.name)

    # 包围盒必须先算：归一化尺寸与爆炸方向都依赖它
    for part in parts:
        part.bbox = bbox_of(deps, part.shape)

    # 归一化：整体包围盒最大边 → 1.0
    overall = (
        min(p.bbox[0] for p in parts), min(p.bbox[1] for p in parts), min(p.bbox[2] for p in parts),
        max(p.bbox[3] for p in parts), max(p.bbox[4] for p in parts), max(p.bbox[5] for p in parts),
    )
    dimensions = (overall[3] - overall[0], overall[4] - overall[1], overall[5] - overall[2])
    max_dim = max(float(v) for v in dimensions) or 1.0
    scale = 1.0 / max_dim

    t_mesh = time.time()
    for part in parts:
        try:
            mesh_part(deps, part, tolerance, angular)
        except Exception as exc:  # noqa: BLE001 - 单个零件失败要标记但不中断
            part.error = f"{type(exc).__name__}: {exc}"
            part.triangles = 0

    glb_path = out_dir / f"{mid}.glb"
    ok_parts = [p for p in parts if p.triangles > 0]
    if not ok_parts:
        raise RuntimeError("所有零件三角化都失败：" + "；".join(p.error for p in parts if p.error))
    write_glb(deps, ok_parts, glb_path, mid, scale)
    t_write = time.time() - t_mesh

    # 网格化失败的零件不在 GLB 里，也不能写进 manifest（否则加载器报节点不存在）。
    manifest = build_manifest(mid, ok_parts, dimensions, scale)
    manifest_path = out_dir / f"{mid}.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    stats = {
        "file": path.name,
        "model_id": mid,
        "parts": len(parts),
        "triangles": sum(p.triangles for p in parts),
        "glb_bytes": glb_path.stat().st_size,
        "elapsed": round(time.time() - started, 2),
        "warnings": [],
        "triangles_by_node": {p.node_name: f"{p.triangles:,}" for p in parts},
        "volume_by_node": {p.node_name: _format_volume(p.volume_mm3) for p in parts},
        "failed": [p.node_name for p in parts if p.error],
    }
    if stats["triangles"] > TRIANGLE_WARN:
        stats["warnings"].append(
            f"三角面 {stats['triangles']} 超过 {TRIANGLE_WARN}，建议 --tolerance 调大（如 0.3）或减面"
        )
    if meta["format"] == "IGES" and not any(p.volume_mm3 for p in parts):
        stats["warnings"].append("IGES 无实体拓扑：体积列显示 —（曲面围成的壳没有封闭体积）")
    if stats["failed"]:
        stats["warnings"].append(
            "零件网格化失败，已从 GLB 与 manifest 排除：" + ", ".join(stats["failed"])
        )
    return manifest, stats


# ---------------------------------------------------------------------------
# 控制台表格
# ---------------------------------------------------------------------------


def _width(text: str) -> int:
    """终端显示宽度（中文按 2 列）。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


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


def _format_volume(value: float | None) -> str:
    """体积显示：壳/曲面（无封闭体积）显示 —，不显示负数糊弄人。"""
    if not value:
        return "—"
    return f"{value:,.0f}"


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def collect_inputs(source: Path, recursive: bool) -> list[Path]:
    if source.is_file():
        return [source]
    if not source.is_dir():
        raise SystemExit(f"输入不存在：{source}")
    iterator = source.rglob("*") if recursive else source.glob("*")
    return sorted(p for p in iterator if p.is_file() and p.suffix.lower() in CAD_SUFFIXES)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="STEP/IGES → GLB + manifest v1（OCP 无头转换，离线工具）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("input", help="STEP/STP/IGES/IGS 文件，或包含它们的目录")
    parser.add_argument("-o", "--out", default="assets3d/models", help="输出目录")
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE_MM,
                        help="网格线性精度（模型单位，STEP 为 mm；越小越精细）")
    parser.add_argument("--angular-tolerance", type=float, default=DEFAULT_ANGULAR_TOLERANCE,
                        help="网格角度精度（弧度）")
    parser.add_argument("--model-id", default=None, help="覆盖 model_id（仅单文件时有效）")
    parser.add_argument("--no-recursive", action="store_true", help="目录模式不递归")
    parser.add_argument("--json", action="store_true", help="额外输出机器可读的汇总 JSON")
    args = parser.parse_args()

    source = Path(args.input).expanduser()
    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    inputs = collect_inputs(source, recursive=not args.no_recursive)
    if not inputs:
        print(f"未找到 CAD 文件（{'/'.join(sorted(CAD_SUFFIXES))}）：{source}", file=sys.stderr)
        return 1
    if len(inputs) > 1 and args.model_id:
        print("目录批量模式下 --model-id 无效，已忽略", file=sys.stderr)

    deps = _import_cad()
    reader = CadReader(deps)

    summaries = []
    ok, failed = 0, 0
    partial = 0  # 文件级成功但有零件网格化失败：README 承诺这属于失败（返回码 2）
    for path in inputs:
        started = time.time()
        print(f"\n▶ {path}")
        try:
            manifest, stats = convert_one(
                deps,
                reader,
                path,
                out_dir,
                args.tolerance,
                args.angular_tolerance,
                args.model_id if len(inputs) == 1 else None,
            )
        except Exception as exc:  # noqa: BLE001 - 批量任务单文件失败不中断
            failed += 1
            print(f"FAIL {path.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
            if not isinstance(exc, RuntimeError):
                traceback.print_exc()
            summaries.append({"file": str(path), "ok": False, "error": f"{type(exc).__name__}: {exc}"})
            continue

        # 表格直接用 convert_one 已算好的逐零件统计
        print_table(manifest, stats)
        print(
            f"  → {stats['model_id']}.glb  {stats['glb_bytes'] / 1024 / 1024:.2f} MB"
            f" | 零件 {stats['parts']} | 三角面 {stats['triangles']:,}"
            f" | 包围盒 {manifest['dimensions_mm']} mm | 用时 {stats['elapsed']}s"
        )
        for warning in stats["warnings"]:
            print(f"  ⚠ {warning}")
        if stats["failed"]:
            print(f"  ⚠ 失败零件：{', '.join(stats['failed'])}")
            partial += 1
        ok += 1
        summaries.append({"file": str(path), "ok": True, **stats, "manifest": str(out_dir / f"{stats['model_id']}.json")})

    if partial:
        print(f"\n注意：{partial} 个文件有零件网格化失败（GLB 已生成，但零件不完整）")
    print(f"\n完成：成功 {ok}，失败 {failed}；输出目录 {out_dir}")
    if args.json:
        print(json.dumps(summaries, ensure_ascii=False, indent=2))
    # 文件级全成功但存在失败零件时也返回 2：调用方（入库脚本）必须能发现缺件
    return 0 if failed == 0 and partial == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
