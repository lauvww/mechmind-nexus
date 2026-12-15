"""实验配置校验（严格白名单，不执行任何教师填写的脚本）。

实验配置只描述教学语义与求解器绑定，不允许出现可执行字段；所有参数绑定与
输出源都必须在白名单内，并且要能对应到关联三维资产 manifest 中真实存在的
运动学节点 / 约束 / 驱动，或者 motions 声明式运动节点。
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional

from fastapi import HTTPException

from app.models.experiment import EXPERIMENT_TYPES

CONFIG_VERSION = 1
CONFIG_TOP_KEYS = {
    "version",
    "experiment_type",
    "asset_id",
    "difficulty",
    "model_binding",
    "parameters",
    "outputs",
    "sampling",
    "guide",
    "questions",
    "evaluation",
}
MOTION_SYSTEMS = ("kinematics", "motions", "none")
SUPPORTED_CONSTRAINTS = {"revolute", "prismatic", "distance", "gear", "belt", "screw", "cam", "fixed"}
GEOMETRY_BINDINGS = {
    "geometry.crank_length",
    "geometry.rod_length",
    "geometry.slider_width",
    "geometry.slider_height",
    "geometry.slider_length",
}
PARAM_BINDINGS = {
    "driver.rpm",
    "driver.angle",
    "driver.direction",
    "playback.speed",
} | GEOMETRY_BINDINGS
OUTPUT_SOURCES = {
    "driver_angle",
    "point_x",
    "point_y",
    "body_rotation",
    "motion_rpm",
    "motion_angle",
}
QUESTION_TYPES = {"number", "choice", "text"}
DIFFICULTIES = {"basic", "intermediate", "advanced"}
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(float(value)):
        return None
    return float(value)


def crank_slider_geometry_error(crank_length: Any, rod_length: Any) -> Optional[str]:
    """对心曲柄滑块可整周旋转条件：连杆长度必须大于曲柄长度。"""
    crank = _num(crank_length)
    rod = _num(rod_length)
    if crank is None or rod is None:
        return "曲柄长度与连杆长度必须为有效数字"
    if crank <= 0 or rod <= 0:
        return "曲柄长度与连杆长度必须为正数"
    if rod <= crank + 1e-6:
        return "当前连杆长度和曲柄长度组合无法形成有效的完整运动周期（需连杆长度 > 曲柄长度）"
    return None


def _check_kinematics_manifest(manifest: dict) -> list[str]:
    errors: list[str] = []
    spec = manifest.get("kinematics")
    if not isinstance(spec, dict):
        return ["运动学实验要求 manifest 含 kinematics 约束图"]
    nodes = manifest.get("nodes")
    node_names = set(nodes.keys()) if isinstance(nodes, dict) else set()
    bodies = spec.get("bodies")
    if not isinstance(bodies, list) or not bodies:
        errors.append("kinematics.bodies 不能为空")
        bodies = []
    body_ids: set[str] = set()
    body_nodes: dict[str, str] = {}
    for index, body in enumerate(bodies):
        if not isinstance(body, dict):
            errors.append(f"kinematics.bodies[{index}] 必须是对象")
            continue
        body_id = body.get("id")
        node = body.get("node")
        if not isinstance(body_id, str) or not body_id:
            errors.append(f"kinematics.bodies[{index}].id 无效")
            continue
        if body_id in body_ids:
            errors.append(f"kinematics.bodies 的 id 重复：{body_id}")
        body_ids.add(body_id)
        if not isinstance(node, str) or not node:
            errors.append(f"构件 {body_id} 缺少 node 节点名")
            continue
        body_nodes[body_id] = node
        if node_names and node not in node_names:
            errors.append(f"构件 {body_id} 引用的节点「{node}」不在 manifest.nodes 中")
    points = spec.get("points")
    point_keys: set[str] = set()
    if not isinstance(points, dict):
        errors.append("kinematics.points 必须是对象")
        points = {}
    for body_id, point_map in points.items():
        if body_id not in body_ids:
            errors.append(f"kinematics.points 引用了不存在的构件「{body_id}」")
            continue
        if not isinstance(point_map, dict):
            errors.append(f"kinematics.points.{body_id} 必须是对象")
            continue
        for name, coord in point_map.items():
            if not isinstance(coord, (list, tuple)) or len(coord) not in (2, 3):
                errors.append(f"运动学点 {body_id}.{name} 必须是 [x,y] 或 [x,y,z]")
                continue
            if any(_num(item) is None for item in coord):
                errors.append(f"运动学点 {body_id}.{name} 坐标必须是有限数字")
            point_keys.add(f"{body_id}.{name}")

    constraints = spec.get("constraints")
    if not isinstance(constraints, list):
        errors.append("kinematics.constraints 必须是数组")
        constraints = []
    def _point_ok(ref: Any, where: str) -> None:
        if not isinstance(ref, str) or "." not in ref:
            errors.append(f"{where} 的点引用格式应为 构件.点")
            return
        body_id, name = ref.split(".", 1)
        if body_id not in body_ids:
            errors.append(f"{where} 引用了不存在的构件「{body_id}」")
        elif ref not in point_keys:
            errors.append(f"{where} 引用了不存在的点「{ref}」")

    for index, constraint in enumerate(constraints):
        if not isinstance(constraint, dict):
            errors.append(f"约束[{index}] 必须是对象")
            continue
        ctype = constraint.get("type")
        if ctype not in SUPPORTED_CONSTRAINTS:
            errors.append(f"约束[{index}] 类型「{ctype}」不被现有求解器支持")
            continue
        if ctype == "revolute":
            _point_ok(constraint.get("a"), f"约束[{index}].a")
            _point_ok(constraint.get("b"), f"约束[{index}].b")
        elif ctype == "prismatic":
            body = constraint.get("body")
            if body not in body_ids:
                errors.append(f"约束[{index}].body 引用了不存在的构件「{body}」")
            line = constraint.get("line")
            if not isinstance(line, dict):
                errors.append(f"约束[{index}].line 缺失")
            else:
                through = line.get("through")
                axis = line.get("axis")
                if not isinstance(through, list) or len(through) < 2:
                    errors.append(f"约束[{index}].line.through 无效")
                if not isinstance(axis, list) or len(axis) < 2:
                    errors.append(f"约束[{index}].line.axis 无效")
                elif abs(float(axis[0] or 0)) < 1e-12 and abs(float(axis[1] or 0)) < 1e-12:
                    errors.append(f"约束[{index}] 导路方向退化")
            if constraint.get("point"):
                _point_ok(f"{body}.{constraint['point']}", f"约束[{index}].point")
        elif ctype == "distance":
            _point_ok(constraint.get("a"), f"约束[{index}].a")
            _point_ok(constraint.get("b"), f"约束[{index}].b")
        elif ctype in ("gear", "belt"):
            for field in ("a", "b"):
                if constraint.get(field) not in body_ids:
                    errors.append(f"约束[{index}].{field} 引用了不存在的构件")
        elif ctype == "screw":
            if constraint.get("body") not in body_ids:
                errors.append(f"约束[{index}].body 引用了不存在的构件")
        elif ctype == "cam":
            for field in ("follower", "driver"):
                if constraint.get(field) not in body_ids:
                    errors.append(f"约束[{index}].{field} 引用了不存在的构件")
        elif ctype == "fixed":
            if constraint.get("body") not in body_ids:
                errors.append(f"约束[{index}].body 引用了不存在的构件")
    drivers = spec.get("drivers")
    if not isinstance(drivers, list) or len(drivers) != 1:
        errors.append("kinematics.drivers 必须且只能有一个驱动（多驱动/差动暂不支持）")
        drivers = drivers if isinstance(drivers, list) else []
    angle_driver_ok = False
    ground = {b.get("id") for b in bodies if isinstance(b, dict) and b.get("ground")}
    fixed = {
        c.get("body") for c in constraints if isinstance(c, dict) and c.get("type") == "fixed"
    }
    movable = [bid for bid in body_ids if bid not in ground and bid not in fixed]
    if not movable:
        errors.append("机构没有可动构件")
    if drivers:
        driver = drivers[0]
        if not isinstance(driver, dict):
            errors.append("kinematics.drivers[0] 必须是对象")
        else:
            body = driver.get("body")
            if body not in body_ids:
                errors.append(f"驱动引用了不存在的构件「{body}」")
            elif body in ground or body in fixed:
                errors.append(f"驱动构件「{body}」是机架或固定件，无法驱动")
            rpm = _num(driver.get("rpm"))
            if driver.get("type") != "angle":
                errors.append("运动学实验仅支持 angle 角度驱动")
            elif rpm is None or rpm <= 0:
                errors.append("角度驱动 rpm 必须为正数")
            else:
                angle_driver_ok = True
    # 自由度：仅静态计数，dof < 0 为冗余约束（教学模型常见），dof > 0 提示约束不足
    rows = 0
    for c in constraints:
        if not isinstance(c, dict):
            continue
        ctype = c.get("type")
        if ctype in ("revolute", "prismatic"):
            rows += 2
        elif ctype in ("distance", "gear", "belt", "screw", "cam"):
            rows += 1
    dof = (len(movable) * 3) - (rows + len(drivers))
    if dof > 0:
        errors.append(f"机构约束不足（自由度 {dof}），运动不唯一")
    return errors


def _motion_specs(manifest: dict) -> dict[str, dict]:
    result: dict[str, dict] = {}
    motions = manifest.get("motions")
    if not isinstance(motions, list):
        return result
    for item in motions:
        if not isinstance(item, dict):
            continue
        node = item.get("node")
        if isinstance(node, str) and node:
            result.setdefault(node, item)
    return result


def validate_experiment_config(
    config: Any,
    *,
    manifest: Optional[dict],
    asset_id: Optional[int] = None,
    asset_status: Optional[str] = None,
    asset_glb_path: str = "",
    require_asset_ready: bool = True,
) -> dict:
    """校验实验配置。返回 ``{"valid", "errors", "warnings", "stats"}``。"""
    errors: list[str] = []
    warnings: list[str] = []
    stats: dict[str, Any] = {}
    if not isinstance(config, dict):
        return {"valid": False, "errors": ["实验配置必须是 JSON 对象"], "warnings": [], "stats": {}}

    extra = sorted(set(config.keys()) - CONFIG_TOP_KEYS)
    if extra:
        errors.append(f"配置包含不允许的字段：{', '.join(extra)}（禁止脚本或未知扩展字段）")
    if config.get("version") != CONFIG_VERSION:
        errors.append(f"配置 version 必须为 {CONFIG_VERSION}")
    exp_type = config.get("experiment_type")
    if exp_type not in EXPERIMENT_TYPES:
        errors.append(f"experiment_type 必须是 {'/'.join(EXPERIMENT_TYPES)}")
    if asset_id is not None and config.get("asset_id") is not None and int(config.get("asset_id")) != int(asset_id):
        errors.append("config.asset_id 与实验关联的三维资产不一致")
    difficulty = config.get("difficulty", "basic")
    if difficulty not in DIFFICULTIES:
        errors.append("difficulty 必须是 basic/intermediate/advanced")

    binding = config.get("model_binding")
    if not isinstance(binding, dict):
        errors.append("model_binding 必须是对象")
        binding = {}
    extra_binding = sorted(set(binding.keys()) - {"motion_system", "driver_node", "output_nodes", "geometry_adapter"})
    if extra_binding:
        errors.append(f"model_binding 包含不允许的字段：{', '.join(extra_binding)}")
    motion_system = binding.get("motion_system")
    if motion_system not in MOTION_SYSTEMS:
        errors.append("model_binding.motion_system 必须是 kinematics/motions/none")
    geometry_adapter = binding.get("geometry_adapter")
    if geometry_adapter not in (None, "crank_slider"):
        errors.append("model_binding.geometry_adapter 仅支持 crank_slider")
        geometry_adapter = None

    # ---- manifest 基础检查 ----
    if not isinstance(manifest, dict) or not manifest:
        errors.append("关联三维资产缺少有效 manifest")
        manifest = {}
    nodes = manifest.get("nodes") if isinstance(manifest.get("nodes"), dict) else {}
    motions = manifest.get("motions") if isinstance(manifest.get("motions"), list) else []
    if require_asset_ready:
        if asset_status != "published":
            errors.append("关联三维资产未发布（仅已发布资产可用于发布实验）")
        if asset_glb_path:
            if not manifest.get("dimensions_mm") and not manifest.get("scale_to_unit"):
                errors.append("GLB 资产 manifest 缺少 dimensions_mm / scale_to_unit，运动学无法换算")
        else:
            primitive = manifest.get("primitive")
            if not isinstance(primitive, dict):
                errors.append("无 GLB 的参数化资产必须提供 primitive 定义")
            elif primitive.get("unit") != "mm":
                errors.append("primitive.unit 必须为 mm")

    if motion_system == "kinematics":
        if manifest.get("motions"):
            warnings.append("该资产同时声明了 motions；运动学实验运行时只使用 kinematics 约束图")
        errors.extend(_check_kinematics_manifest(manifest))
        spec = manifest.get("kinematics") if isinstance(manifest.get("kinematics"), dict) else {}
        bodies = spec.get("bodies") if isinstance(spec.get("bodies"), list) else []
        if geometry_adapter == "crank_slider":
            primitive = manifest.get("primitive")
            if not isinstance(primitive, dict):
                errors.append("crank_slider 几何参数化要求资产为 primitive 参数化模型")
        stats = {
            "motion_system": "kinematics",
            "bodies": len(bodies),
            "has_angle_driver": bool(spec.get("drivers")),
        }
    elif motion_system == "motions":
        if manifest.get("kinematics"):
            errors.append("motions 声明式运动资产不得同时带 kinematics（两套机制不能混用）")
        if not motions:
            errors.append("motions 实验要求 manifest.motions 非空")
        motion_map = _motion_specs(manifest)
        driver_node = binding.get("driver_node")
        if not isinstance(driver_node, str) or driver_node not in motion_map:
            errors.append(f"model_binding.driver_node 必须是 manifest.motions 中存在的运动节点")
        out_nodes = binding.get("output_nodes")
        if out_nodes is not None:
            if not isinstance(out_nodes, list):
                errors.append("model_binding.output_nodes 必须是节点名数组")
            else:
                for node in out_nodes:
                    if not isinstance(node, str) or node not in motion_map:
                        errors.append(f"model_binding.output_nodes 包含未声明运动的节点「{node}」")
        if geometry_adapter:
            errors.append("motions 资产不支持几何参数化重建")
        warnings.append("motions 为运动关系演示（按声明转速驱动节点），不做逐齿接触/摩擦/动力学仿真")
        stats = {"motion_system": "motions", "motion_nodes": len(motion_map)}
    elif motion_system == "none":
        if motions or manifest.get("kinematics"):
            warnings.append("资产带运动声明，但实验未启用运动系统")
        stats = {"motion_system": "none"}

    # ---- 参数 ----
    parameters = config.get("parameters")
    if not isinstance(parameters, list) or not parameters:
        errors.append("parameters 至少需要一个参数")
        parameters = []
    if len(parameters) > 12:
        errors.append("parameters 不能超过 12 个")
    seen_keys: set[str] = set()
    seen_bindings: dict[str, str] = {}
    param_map: dict[str, dict] = {}
    for index, item in enumerate(parameters):
        where = f"parameters[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} 必须是对象")
            continue
        allowed = {"key", "label", "unit", "type", "min", "max", "step", "default", "binding"}
        extra_param = sorted(set(item.keys()) - allowed)
        if extra_param:
            errors.append(f"{where} 包含不允许的字段：{', '.join(extra_param)}")
        key = item.get("key")
        if not isinstance(key, str) or not KEY_RE.match(key):
            errors.append(f"{where}.key 必须是小写字母/数字/下划线")
            continue
        if key in seen_keys:
            errors.append(f"参数 key 重复：{key}")
        seen_keys.add(key)
        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            errors.append(f"参数 {key} 缺少 label")
        unit = item.get("unit", "")
        if not isinstance(unit, str):
            errors.append(f"参数 {key} 的 unit 必须是字符串")
        if item.get("type") != "number":
            errors.append(f"参数 {key} 仅支持 number 类型")
        binding_key = item.get("binding")
        if binding_key not in PARAM_BINDINGS:
            errors.append(f"参数 {key} 的绑定「{binding_key}」不在白名单内")
            binding_key = None
        else:
            if binding_key in seen_bindings:
                errors.append(f"绑定 {binding_key} 被参数 {seen_bindings[binding_key]} 与 {key} 重复占用")
            seen_bindings[binding_key] = key
        minimum = _num(item.get("min"))
        maximum = _num(item.get("max"))
        default = _num(item.get("default"))
        step = _num(item.get("step"))
        if minimum is None or maximum is None or default is None or step is None:
            errors.append(f"参数 {key} 的 min/max/default/step 必须为有限数字")
            continue
        if minimum >= maximum:
            errors.append(f"参数 {key} 的范围无效：min 必须小于 max")
        if step <= 0:
            errors.append(f"参数 {key} 的 step 必须大于 0")
        if default < minimum or default > maximum:
            errors.append(f"参数 {key} 的 default 超出 [min, max] 范围")
        if isinstance(binding_key, str) and binding_key.startswith("geometry."):
            if geometry_adapter != "crank_slider":
                errors.append(f"参数 {key} 绑定了几何参数，但当前资产/配置不支持几何参数化")
        if binding_key == "driver.rpm":
            if default > 0 and minimum < 0:
                errors.append(f"参数 {key}（输入转速）范围应保持非负或明确零位，min 不能为负")
        if binding_key == "driver.direction":
            if minimum > -1 or maximum < 1:
                errors.append(f"参数 {key}（方向）范围必须同时包含 -1 与 1")
            if default not in (-1.0, 1.0):
                errors.append(f"参数 {key}（方向）默认值必须为 1 或 -1")
        if binding_key == "playback.speed" and minimum <= 0:
            errors.append(f"参数 {key}（播放速度）必须大于 0")
        if binding_key == "driver.angle":
            if minimum < 0 or maximum > 360:
                errors.append(f"参数 {key}（驱动角）范围应在 0~360°")
            if motions and motion_system == "motions":
                errors.append(f"参数 {key}：motions 运动系统不支持按角度定位")
        cleaned = dict(item)
        cleaned["min"] = minimum
        cleaned["max"] = maximum
        cleaned["default"] = default
        cleaned["step"] = step
        cleaned["unit"] = unit
        param_map[key] = cleaned

    if motion_system == "motions" and "driver.rpm" not in seen_bindings:
        errors.append("motions 实验必须配置绑定为 driver.rpm 的输入转速参数")

    if geometry_adapter == "crank_slider":
        if "geometry.crank_length" not in seen_bindings or "geometry.rod_length" not in seen_bindings:
            errors.append("曲柄滑块几何参数化必须配置 geometry.crank_length 与 geometry.rod_length 参数")
        else:
            crank_p = param_map.get(seen_bindings["geometry.crank_length"], {})
            rod_p = param_map.get(seen_bindings["geometry.rod_length"], {})
            if crank_p and rod_p:
                if crank_p.get("min", 0) < 20 or crank_p.get("max", 0) > 400:
                    errors.append("曲柄长度范围应在 20~400 mm")
                if rod_p.get("min", 0) < 40 or rod_p.get("max", 0) > 1200:
                    errors.append("连杆长度范围应在 40~1200 mm")
                geo_error = crank_slider_geometry_error(crank_p.get("default"), rod_p.get("default"))
                if geo_error:
                    errors.append(geo_error)
            for bkey in seen_bindings:
                if bkey in ("geometry.slider_width", "geometry.slider_height", "geometry.slider_length"):
                    item = param_map.get(seen_bindings[bkey], {})
                    if item.get("min", 0) < 10 or item.get("max", 0) > 300:
                        errors.append(f"{item.get('label', bkey)} 范围应在 10~300 mm")

    # ---- 输出 ----
    outputs = config.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        errors.append("outputs 至少需要一个输出")
        outputs = []
    if len(outputs) > 8:
        errors.append("outputs 不能超过 8 个")
    seen_outputs: set[str] = set()
    kin_points = {}
    kin_bodies: set[str] = set()
    kin_driver_ok = False
    if isinstance(manifest.get("kinematics"), dict):
        pts = manifest["kinematics"].get("points")
        if isinstance(pts, dict):
            for bid, pm in pts.items():
                if isinstance(pm, dict):
                    for name in pm:
                        kin_points[f"{bid}.{name}"] = True
        bodies = manifest["kinematics"].get("bodies")
        if isinstance(bodies, list):
            kin_bodies = {
                str(b.get("id")) for b in bodies if isinstance(b, dict) and b.get("id")
            }
        drivers = manifest["kinematics"].get("drivers")
        if isinstance(drivers, list) and drivers and isinstance(drivers[0], dict):
            kin_driver_ok = drivers[0].get("type") == "angle"
    motion_map = _motion_specs(manifest)
    for index, item in enumerate(outputs):
        where = f"outputs[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} 必须是对象")
            continue
        allowed = {"key", "label", "unit", "source", "body", "point", "node"}
        extra_out = sorted(set(item.keys()) - allowed)
        if extra_out:
            errors.append(f"{where} 包含不允许的字段：{', '.join(extra_out)}")
        key = item.get("key")
        if not isinstance(key, str) or not KEY_RE.match(key):
            errors.append(f"{where}.key 必须是小写字母/数字/下划线")
            continue
        if key in seen_outputs:
            errors.append(f"输出 key 重复：{key}")
        seen_outputs.add(key)
        if not isinstance(item.get("label"), str) or not item["label"].strip():
            errors.append(f"输出 {key} 缺少 label")
        source = item.get("source")
        if source not in OUTPUT_SOURCES:
            errors.append(f"输出 {key} 的 source「{source}」不在白名单内")
            continue
        if motion_system == "kinematics":
            if source == "driver_angle":
                if not kin_driver_ok:
                    errors.append(f"输出 {key}：资产没有可用的角度驱动")
            elif source in ("point_x", "point_y"):
                body, point = item.get("body"), item.get("point")
                if not isinstance(body, str) or not isinstance(point, str) or f"{body}.{point}" not in kin_points:
                    errors.append(f"输出 {key}：point_x/point_y 需要存在于 kinematics.points 的 body/point")
            elif source == "body_rotation":
                body = item.get("body")
                if not isinstance(body, str) or body not in kin_bodies:
                    errors.append(f"输出 {key}：body_rotation 的 body 不在 kinematics.bodies 中")
            elif source in ("motion_rpm", "motion_angle"):
                errors.append(f"输出 {key}：kinematics 实验不能读取 motions 节点「{item.get('node')}」")
        elif motion_system == "motions":
            if source in ("motion_rpm", "motion_angle"):
                node = item.get("node")
                if not isinstance(node, str) or node not in motion_map:
                    errors.append(f"输出 {key}：节点「{node}」没有 motions 运动声明")
                elif motion_map[node].get("type") not in ("rotate", "spin"):
                    if source == "motion_rpm":
                        errors.append(f"输出 {key}：节点「{node}」不是旋转运动，不能输出 motion_rpm")
            elif source == "driver_angle":
                if binding.get("driver_node") not in motion_map:
                    errors.append(f"输出 {key}：motions 实验缺少 driver_node")
            else:
                errors.append(f"输出 {key}：motions 实验不支持 source={source}")
        else:
            errors.append(f"输出 {key}：当前实验未启用运动系统，无法输出 {source}")

    # ---- 采样 ----
    sampling = config.get("sampling", {"angle_step": 2, "full_cycle": True})
    if not isinstance(sampling, dict):
        errors.append("sampling 必须是对象")
    else:
        extra_sampling = sorted(set(sampling.keys()) - {"angle_step", "full_cycle"})
        if extra_sampling:
            errors.append(f"sampling 包含不允许的字段：{', '.join(extra_sampling)}")
        step = _num(sampling.get("angle_step", 2))
        if step is None or step < 0.5 or step > 15:
            errors.append("sampling.angle_step 必须在 0.5~15° 之间")
        if sampling.get("full_cycle", True) is not True:
            errors.append("sampling.full_cycle 必须为 true（完整周期采样）")

    # ---- 教学流程：guide / questions / evaluation ----
    guide = config.get("guide")
    if not isinstance(guide, dict):
        errors.append("guide 必须是对象")
    else:
        extra_guide = sorted(set(guide.keys()) - {"goal", "principle", "steps", "instructions"})
        if extra_guide:
            errors.append(f"guide 包含不允许的字段：{', '.join(extra_guide)}")
        if not isinstance(guide.get("goal"), str) or not guide["goal"].strip():
            errors.append("guide.goal 不能为空")
        for field in ("principle",):
            if field in guide and not isinstance(guide[field], str):
                errors.append(f"guide.{field} 必须是字符串")
        for field in ("steps", "instructions"):
            if field in guide:
                values = guide[field]
                if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
                    errors.append(f"guide.{field} 必须是字符串数组")

    questions = config.get("questions")
    if not isinstance(questions, dict):
        errors.append("questions 必须是对象（含 prediction / analysis）")
        questions = {}
    extra_q = sorted(set(questions.keys()) - {"prediction", "analysis"})
    if extra_q:
        errors.append(f"questions 包含不允许的字段：{', '.join(extra_q)}")
    for group_name in ("prediction", "analysis"):
        group = questions.get(group_name, [])
        if not isinstance(group, list):
            errors.append(f"questions.{group_name} 必须是数组")
            continue
        if len(group) > 6:
            errors.append(f"questions.{group_name} 不能超过 6 题")
        seen_q: set[str] = set()
        for index, q in enumerate(group):
            where = f"questions.{group_name}[{index}]"
            if not isinstance(q, dict):
                errors.append(f"{where} 必须是对象")
                continue
            extra = sorted(set(q.keys()) - {
                "key", "prompt", "type", "options", "expected", "tolerance", "unit", "points",
            })
            if extra:
                errors.append(f"{where} 包含不允许的字段：{', '.join(extra)}")
            qkey, prompt = q.get("key"), q.get("prompt")
            if not isinstance(qkey, str) or not KEY_RE.match(qkey):
                errors.append(f"{where}.key 无效")
            elif qkey in seen_q:
                errors.append(f"{where}.key 重复：{qkey}")
            else:
                seen_q.add(qkey)
            if not isinstance(prompt, str) or not prompt.strip():
                errors.append(f"{where}.prompt 不能为空")
            qtype = q.get("type")
            if qtype not in QUESTION_TYPES:
                errors.append(f"{where}.type 必须是 number/choice/text")
                continue
            points = _num(q.get("points", 10))
            if points is None or points <= 0 or points > 100:
                errors.append(f"{where}.points 必须在 0~100 之间")
            if qtype == "number":
                if _num(q.get("expected")) is None:
                    errors.append(f"{where} 为数值题时必须提供 expected")
                tol = _num(q.get("tolerance", 0))
                if tol is None or tol < 0:
                    errors.append(f"{where}.tolerance 必须为非负数字")
            elif qtype == "choice":
                options = q.get("options")
                if not isinstance(options, list) or len(options) < 2 or any(not isinstance(o, str) or not o.strip() for o in options):
                    errors.append(f"{where} 为选择题时必须提供至少两个选项")
                if not isinstance(q.get("expected"), str):
                    errors.append(f"{where} 为选择题时必须提供 expected（正确选项文本）")

    evaluation = config.get("evaluation")
    if not isinstance(evaluation, dict):
        errors.append("evaluation 必须是对象")
    else:
        extra_eval = sorted(set(evaluation.keys()) - {"criteria"})
        if extra_eval:
            errors.append(f"evaluation 包含不允许的字段：{', '.join(extra_eval)}")
        criteria = evaluation.get("criteria")
        if not isinstance(criteria, list) or not criteria:
            errors.append("evaluation.criteria 至少需要一个评价标准")
        else:
            seen_c: set[str] = set()
            weight_total = 0.0
            for index, c in enumerate(criteria):
                where = f"evaluation.criteria[{index}]"
                if not isinstance(c, dict):
                    errors.append(f"{where} 必须是对象")
                    continue
                extra = sorted(set(c.keys()) - {"key", "label", "weight", "description"})
                if extra:
                    errors.append(f"{where} 包含不允许的字段：{', '.join(extra)}")
                ckey = c.get("key")
                if not isinstance(ckey, str) or not KEY_RE.match(ckey):
                    errors.append(f"{where}.key 无效")
                elif ckey in seen_c:
                    errors.append(f"{where}.key 重复：{ckey}")
                else:
                    seen_c.add(ckey)
                if not isinstance(c.get("label"), str) or not c["label"].strip():
                    errors.append(f"{where}.label 不能为空")
                weight = _num(c.get("weight"))
                if weight is None or weight <= 0:
                    errors.append(f"{where}.weight 必须为正数")
                else:
                    weight_total += weight
                if "description" in c and not isinstance(c["description"], str):
                    errors.append(f"{where}.description 必须是字符串")
            if weight_total <= 0:
                errors.append("evaluation.criteria 权重之和必须大于 0")

    stats.update({"parameters": len(parameters), "outputs": len(outputs)})
    return {"valid": not errors, "errors": errors, "warnings": warnings, "stats": stats}


def assert_config_structural(config: dict) -> None:
    """保存草稿时的轻量结构校验：不要求资产已发布，但类型/白名单必须合法。"""
    if not isinstance(config, dict):
        raise HTTPException(status_code=422, detail="实验配置必须是 JSON 对象")
    extra = sorted(set(config.keys()) - CONFIG_TOP_KEYS)
    if extra:
        raise HTTPException(status_code=422, detail=f"实验配置包含不允许的字段：{', '.join(extra)}")
    if config.get("version") != CONFIG_VERSION:
        raise HTTPException(status_code=422, detail=f"实验配置 version 必须为 {CONFIG_VERSION}")
    if config.get("experiment_type") not in EXPERIMENT_TYPES:
        raise HTTPException(status_code=422, detail="实验类型无效")
