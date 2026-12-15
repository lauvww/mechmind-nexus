"""内置虚拟实验种子（迁移 v26 在已有资产的库上幂等写入）。

这些是真实可运行的实验配置：曲柄滑块/四杆复用 kinematics 约束图，
齿轮系复用 motions 声明式运动；几何参数化曲柄滑块由前端程序化图元
按相同公式重建。测试库为空时不写入，避免污染自动化测试夹具。
"""

from __future__ import annotations

import json
from typing import Any

CRANK_SLIDER_NAME = "参数化曲柄滑块机构"


def build_crank_slider_manifest(
    crank_length: float = 140.0,
    rod_length: float = 360.0,
    slider_length: float = 80.0,
    slider_height: float = 50.0,
) -> dict[str, Any]:
    """生成参数化曲柄滑块 manifest（几何 + 运动学约束图完全一致）。"""
    r = float(crank_length)
    l = float(rod_length)
    sw = float(slider_length)
    sh = float(slider_height)
    x_min = -160.0
    x_max = r + l + sw / 2 + 100.0
    total = x_max - x_min
    cx = (x_min + x_max) / 2
    return {
        "nodes": {
            "曲柄": {"label": "曲柄"},
            "连杆": {"label": "连杆"},
            "滑块": {"label": "滑块"},
            "机架与导轨": {"label": "机架与导轨"},
        },
        "motions": [],
        "explode": {"mode": "radial", "distance": 0.55},
        "assembly_steps": ["机架与导轨", "曲柄", "滑块", "连杆"],
        "primitive": {
            "unit": "mm",
            "root": {
                "id": "crank_slider",
                "geometry": {
                    "type": "assembly",
                    "children": [
                        {
                            "id": "机架与导轨",
                            "name": "机架与导轨",
                            "material": "ht250",
                            "position": [0, 0, 0],
                            "geometry": {
                                "type": "assembly",
                                "children": [
                                    {
                                        "id": "frame_base",
                                        "geometry": {
                                            "type": "box",
                                            "size": [total, 22, 18],
                                            "center": [cx, -26, 0],
                                        },
                                    },
                                    {
                                        "id": "frame_pivot_boss",
                                        "geometry": {
                                            "type": "cylinder",
                                            "radius": 34,
                                            "height": 26,
                                            "axis": "z",
                                            "center": [0, 0, 0],
                                        },
                                    },
                                ],
                            },
                        },
                        {
                            "id": "曲柄",
                            "name": "曲柄",
                            "material": "steel45",
                            "position": [0, 0, 2],
                            "geometry": {
                                "type": "assembly",
                                "children": [
                                    {
                                        "id": "crank_hub",
                                        "geometry": {
                                            "type": "cylinder",
                                            "radius": 30,
                                            "height": 26,
                                            "axis": "z",
                                            "center": [0, 0, 0],
                                        },
                                    },
                                    {
                                        "id": "crank_arm",
                                        "geometry": {
                                            "type": "box",
                                            "size": [r + 36, 20, 14],
                                            "center": [r / 2, 0, 0],
                                        },
                                    },
                                    {
                                        "id": "crank_pin",
                                        "geometry": {
                                            "type": "cylinder",
                                            "radius": 11,
                                            "height": 28,
                                            "axis": "z",
                                            "center": [r, 0, 0],
                                        },
                                    },
                                ],
                            },
                        },
                        {
                            "id": "连杆",
                            "name": "连杆",
                            "material": "castAl",
                            "position": [r, 0, 10],
                            "geometry": {
                                "type": "assembly",
                                "children": [
                                    {
                                        "id": "rod_body",
                                        "geometry": {
                                            "type": "box",
                                            "size": [l, 18, 12],
                                            "center": [l / 2, 0, 0],
                                        },
                                    },
                                    {
                                        "id": "rod_pin_b",
                                        "geometry": {
                                            "type": "cylinder",
                                            "radius": 12,
                                            "height": 26,
                                            "axis": "z",
                                            "center": [0, 0, 0],
                                        },
                                    },
                                    {
                                        "id": "rod_pin_c",
                                        "geometry": {
                                            "type": "cylinder",
                                            "radius": 12,
                                            "height": 26,
                                            "axis": "z",
                                            "center": [l, 0, 0],
                                        },
                                    },
                                ],
                            },
                        },
                        {
                            "id": "滑块",
                            "name": "滑块",
                            "material": "bronze",
                            "position": [r + l, 0, 18],
                            "geometry": {
                                "type": "assembly",
                                "children": [
                                    {
                                        "id": "slider_block",
                                        "geometry": {
                                            "type": "box",
                                            "size": [sw, sh, 24],
                                            "center": [0, 0, 0],
                                        },
                                    },
                                    {
                                        "id": "slider_pin",
                                        "geometry": {
                                            "type": "cylinder",
                                            "radius": 10,
                                            "height": 30,
                                            "axis": "z",
                                            "center": [0, 0, 0],
                                        },
                                    },
                                ],
                            },
                        },
                    ],
                },
            },
        },
        "kinematics": {
            "kind": "constraint_graph",
            "bodies": [
                {"id": "crank", "node": "曲柄"},
                {"id": "rod", "node": "连杆"},
                {"id": "slider", "node": "滑块"},
                {"id": "frame", "node": "机架与导轨", "ground": True},
            ],
            "points": {
                "crank": {"A": [0, 0, 0], "B": [r, 0, 0]},
                "rod": {"B": [r, 0, 0], "C": [r + l, 0, 0]},
                "slider": {"C": [r + l, 0, 0]},
                "frame": {"A": [0, 0, 0]},
            },
            "constraints": [
                {"type": "revolute", "a": "frame.A", "b": "crank.A"},
                {"type": "revolute", "a": "crank.B", "b": "rod.B"},
                {"type": "revolute", "a": "rod.C", "b": "slider.C"},
                {
                    "type": "prismatic",
                    "body": "slider",
                    "point": "C",
                    "line": {"through": [r + l, 0, 0], "axis": [1, 0, 0]},
                },
            ],
            "drivers": [{"type": "angle", "body": "crank", "rpm": 40}],
        },
    }


def _rpm_param(label: str, unit: str, lo: float, hi: float, step: float, default: float) -> dict:
    return {
        "key": "input_rpm",
        "label": label,
        "unit": unit,
        "type": "number",
        "min": lo,
        "max": hi,
        "step": step,
        "default": default,
        "binding": "driver.rpm",
    }


def _common_playback_params() -> list[dict]:
    return [
        {
            "key": "playback_speed",
            "label": "播放速度",
            "unit": "倍",
            "type": "number",
            "min": 0.25,
            "max": 4,
            "step": 0.25,
            "default": 1,
            "binding": "playback.speed",
        },
        {
            "key": "playback_direction",
            "label": "播放方向",
            "unit": "",
            "type": "number",
            "min": -1,
            "max": 1,
            "step": 2,
            "default": 1,
            "binding": "driver.direction",
        },
    ]


def _evaluation() -> dict:
    return {
        "criteria": [
            {"key": "prediction", "label": "实验预测", "weight": 0.2, "description": "先根据原理预测再动手，预测答案正确。"},
            {"key": "operation", "label": "参数操作与记录", "weight": 0.3, "description": "按要求调节参数、完整运行并保存观察记录。"},
            {"key": "analysis", "label": "数据分析", "weight": 0.3, "description": "读取真实数据、结合曲线回答问题。"},
            {"key": "conclusion", "label": "结论与报告", "weight": 0.2, "description": "结论完整、表达清晰，能联系机械原理知识。"},
        ]
    }


def _text_q(key: str, prompt: str, points: float = 20) -> dict:
    return {"key": key, "prompt": prompt, "type": "text", "points": points}


def _num_q(key: str, prompt: str, expected: float, tol: float, unit: str, points: float) -> dict:
    return {
        "key": key,
        "prompt": prompt,
        "type": "number",
        "expected": expected,
        "tolerance": tol,
        "unit": unit,
        "points": points,
    }


def _choice_q(key: str, prompt: str, options: list[str], expected: str, points: float) -> dict:
    return {
        "key": key,
        "prompt": prompt,
        "type": "choice",
        "options": options,
        "expected": expected,
        "points": points,
    }


def _playback_plus_rpm(lo: float, hi: float, step: float, default: float) -> list[dict]:
    return [_rpm_param("输入转速", "r/min", lo, hi, step, default)] + _common_playback_params()


def _kinematics_config(
    asset_id: int,
    title_goal: str,
    principle: str,
    parameters: list[dict],
    outputs: list[dict],
    predictions: list[dict],
    analyses: list[dict],
    steps: list[str],
    instructions: list[str],
    difficulty: str = "basic",
    geometry_adapter: str | None = None,
) -> dict:
    return {
        "version": 1,
        "experiment_type": "kinematics",
        "asset_id": asset_id,
        "difficulty": difficulty,
        "model_binding": {
            "motion_system": "kinematics",
            "geometry_adapter": geometry_adapter,
        },
        "parameters": parameters,
        "outputs": outputs,
        "sampling": {"angle_step": 2, "full_cycle": True},
        "guide": {
            "goal": title_goal,
            "principle": principle,
            "steps": steps,
            "instructions": instructions,
        },
        "questions": {"prediction": predictions, "analysis": analyses},
        "evaluation": _evaluation(),
    }


def _transmission_config(
    asset_id: int,
    goal: str,
    principle: str,
    driver_node: str,
    output_nodes: list[str],
    outputs: list[dict],
    predictions: list[dict],
    analyses: list[dict],
    steps: list[str],
    instructions: list[str],
) -> dict:
    return {
        "version": 1,
        "experiment_type": "transmission",
        "asset_id": asset_id,
        "difficulty": "intermediate",
        "model_binding": {
            "motion_system": "motions",
            "driver_node": driver_node,
            "output_nodes": output_nodes,
        },
        "parameters": _playback_plus_rpm(10, 120, 5, 60),
        "outputs": outputs,
        "sampling": {"angle_step": 5, "full_cycle": True},
        "guide": {
            "goal": goal,
            "principle": principle,
            "steps": steps,
            "instructions": instructions,
        },
        "questions": {"prediction": predictions, "analysis": analyses},
        "evaluation": _evaluation(),
    }


def build_builtin_experiments(asset_ids: dict[str, int]) -> list[dict[str, Any]]:
    """按资产名映射生成内置实验列表；缺失的资产自动跳过。"""
    items: list[dict[str, Any]] = []

    cs = asset_ids.get(CRANK_SLIDER_NAME)
    if cs:
        items.append(
            {
                "asset_id": cs,
                "asset_name": CRANK_SLIDER_NAME,
                "title": "曲柄滑块机构运动分析实验",
                "description": "通过调节输入转速、曲柄转角与几何尺寸，观察曲柄整周转动与滑块往复移动的关系，采集并分析曲柄转角—滑块位移曲线。",
                "experiment_type": "kinematics",
                "difficulty": "basic",
                "config": _kinematics_config(
                    cs,
                    "理解对心曲柄滑块机构的组成；掌握输入转速与运动周期的关系；能根据真实求解结果分析曲柄转角与滑块位移的关系及几何参数的影响。",
                    "对心曲柄滑块机构由机架、曲柄、连杆和滑块组成。曲柄整周回转，通过连杆带动滑块沿导路往复移动；滑块位置由约束图实时求解得到 x_C = r·cosθ + √(l² − r²·sin²θ)，其中 r 为曲柄长度、l 为连杆长度。只有 l > r 时机构才具有完整运动周期。",
                    [
                        _rpm_param("输入转速", "r/min", 10, 120, 5, 60),
                        {
                            "key": "initial_angle",
                            "label": "曲柄初始转角",
                            "unit": "deg",
                            "type": "number",
                            "min": 0,
                            "max": 360,
                            "step": 1,
                            "default": 0,
                            "binding": "driver.angle",
                        },
                        *_common_playback_params(),
                        {
                            "key": "crank_length",
                            "label": "曲柄长度 r",
                            "unit": "mm",
                            "type": "number",
                            "min": 60,
                            "max": 200,
                            "step": 5,
                            "default": 140,
                            "binding": "geometry.crank_length",
                        },
                        {
                            "key": "rod_length",
                            "label": "连杆长度 l",
                            "unit": "mm",
                            "type": "number",
                            "min": 180,
                            "max": 600,
                            "step": 10,
                            "default": 360,
                            "binding": "geometry.rod_length",
                        },
                        {
                            "key": "slider_length",
                            "label": "滑块长度",
                            "unit": "mm",
                            "type": "number",
                            "min": 40,
                            "max": 120,
                            "step": 5,
                            "default": 80,
                            "binding": "geometry.slider_length",
                        },
                        {
                            "key": "slider_height",
                            "label": "滑块高度",
                            "unit": "mm",
                            "type": "number",
                            "min": 30,
                            "max": 100,
                            "step": 5,
                            "default": 50,
                            "binding": "geometry.slider_height",
                        },
                    ],
                    [
                        {"key": "driver_angle", "label": "曲柄转角", "unit": "deg", "source": "driver_angle"},
                        {"key": "slider_position", "label": "滑块位置 x_C", "unit": "mm", "source": "point_x", "body": "slider", "point": "C"},
                    ],
                    [
                        _num_q("period_60rpm", "输入转速为 60 r/min 时，曲柄旋转一周所需周期是多少秒？（保留两位小数）", 1.0, 0.02, "s", 20),
                        _choice_q("slider_right_end", "对心曲柄滑块机构中，滑块到达最右端时曲柄转角为？", ["0°", "90°", "180°", "270°"], "0°", 15),
                    ],
                    [
                        _num_q("stroke_140_360", "当曲柄长度 140 mm、连杆长度 360 mm 时，滑块最大位置与最小位置之差（行程）约为多少 mm？", 280, 1, "mm", 25),
                        _num_q("period_120rpm", "将输入转速改为 120 r/min 后，运动周期变为多少秒？", 0.5, 0.02, "s", 20),
                        _text_q("curve_feature", "结合曲柄转角—滑块位移曲线，说明滑块位移随曲柄转角变化的特征。", 20),
                    ],
                    [
                        "在「实验预测」中先提交预测答案，再开始操作。",
                        "调节输入转速并开始播放，观察滑块往复运动与周期变化。",
                        "拖动曲柄转角或单步运行，读取当前滑块位置并与实时数据对照。",
                        "在几何参数中调整曲柄长度/连杆长度并提交重建，观察三维模型与曲线变化；尝试不合法组合并记录提示。",
                        "保存 2~3 条观察记录，结合曲线完成「实验分析」并提交实验报告。",
                    ],
                    [
                        "开始/暂停/继续/复位/单步按钮控制实验过程；拖动转角滑块可直接定位到指定角度。",
                        "几何参数修改后点击「应用几何参数」重建模型；若连杆长度不大于曲柄长度，机构无法整周转动，会提示原因并保留原有效模型。",
                        "曲线由浏览器端真实约束求解器逐点采样得到，不使用预设动画或插值数据。",
                    ],
                    geometry_adapter="crank_slider",
                ),
            }
        )

    fourbar_specs = [
        (
            "曲柄摇杆机构",
            "曲柄摇杆机构运动分析实验",
            "曲柄摇杆机构中曲柄能整周转动、摇杆往复摆动。",
            "曲柄为主动件整周回转，通过连杆带动摇杆绕固定铰点往复摆动；摇杆摆角随曲柄转角周期性变化，其范围与各杆长度有关。",
            "crank_rocker",
            [
                {"key": "rocker_angle", "label": "摇杆角位移", "unit": "deg", "source": "body_rotation", "body": "rocker"},
                {"key": "coupler_b_x", "label": "连杆点 B 的 x", "unit": "mm", "source": "point_x", "body": "coupler", "point": "B"},
                {"key": "coupler_b_y", "label": "连杆点 B 的 y", "unit": "mm", "source": "point_y", "body": "coupler", "point": "B"},
            ],
            [
                _choice_q("which_rocker", "在曲柄摇杆机构中，做整周回转的构件是？", ["曲柄", "摇杆", "连杆", "机架"], "曲柄", 15),
                _num_q("period_25rpm", "默认输入转速 25 r/min 时，曲柄转一周的周期是多少秒？", 2.4, 0.03, "s", 20),
            ],
            [
                _num_q("period_50rpm", "输入转速改为 50 r/min 时，运动周期是多少秒？", 1.2, 0.02, "s", 20),
                _text_q("rocker_feature", "根据输入转角—摇杆角位移曲线，描述摇杆摆动的范围与极值位置。", 25),
                _text_q("compare_crank", "曲柄与摇杆的运动形式有什么本质区别？", 20),
            ],
            "existing",
        ),
        (
            "双曲柄机构",
            "双曲柄机构运动分析实验",
            "双曲柄机构中两连架杆均可整周转动。",
            "当最短杆与最长杆长度之和小于或等于其余两杆长度之和，且最短杆为连架杆时，两连架杆均可整周回转，形成双曲柄机构。",
            "double_crank",
            [
                {"key": "follower_rotation", "label": "从动曲柄转角", "unit": "deg", "source": "body_rotation", "body": "follower"},
                {"key": "coupler_b_x", "label": "连杆点 B 的 x", "unit": "mm", "source": "point_x", "body": "coupler", "point": "B"},
                {"key": "coupler_b_y", "label": "连杆点 B 的 y", "unit": "mm", "source": "point_y", "body": "coupler", "point": "B"},
            ],
            [
                _choice_q("continuous_members", "双曲柄机构中能连续整周转动的构件是？", ["仅主动曲柄", "主动曲柄与从动曲柄", "仅从动曲柄", "连杆与机架"], "主动曲柄与从动曲柄", 15),
                _num_q("period_30rpm", "默认输入转速 30 r/min 时，周期约为多少秒？", 2.0, 0.02, "s", 20),
            ],
            [
                _num_q("period_60rpm", "输入转速改为 60 r/min 时，周期是多少秒？", 1.0, 0.02, "s", 20),
                _text_q("nonuniform", "从动曲柄与主动曲柄的转动是否同步？说明你的判断依据。", 25),
            ],
            "double",
        ),
        (
            "平行四边形机构",
            "平行四边形机构运动分析实验",
            "平行四边形机构中两曲柄等长且同向等速转动。",
            "平行四边形机构的两连架杆等长且平行，连杆作平动；主动曲柄与从动曲柄角速度相同、转向一致。",
            "parallelogram",
            [
                {"key": "follower_rotation", "label": "从动曲柄转角", "unit": "deg", "source": "body_rotation", "body": "link3"},
                {"key": "coupler_b_x", "label": "连杆点 B 的 x", "unit": "mm", "source": "point_x", "body": "link2", "point": "B"},
                {"key": "coupler_b_y", "label": "连杆点 B 的 y", "unit": "mm", "source": "point_y", "body": "link2", "point": "B"},
            ],
            [
                _choice_q("same_speed", "平行四边形机构中从动曲柄与主动曲柄的角速度关系是？", ["始终相等且同向", "始终相等且反向", "从动曲柄是主动曲柄的一半", "无规律"], "始终相等且同向", 15),
                _num_q("period_30rpm", "默认输入转速 30 r/min 时，周期是多少秒？", 2.0, 0.02, "s", 20),
            ],
            [
                _num_q("period_90rpm", "输入转速改为 90 r/min 时，周期是多少秒？", 2 / 3, 0.02, "s", 20),
                _text_q("parallel_feature", "结合曲线说明平行四边形机构中连杆上点 B 的运动轨迹有什么特点。", 25),
            ],
            "parallel",
        ),
    ]

    for asset_name, title, goal, principle, _kind, outputs, preds, analyses, _extra in fourbar_specs:
        aid = asset_ids.get(asset_name)
        if not aid:
            continue
        items.append(
            {
                "asset_id": aid,
                "asset_name": asset_name,
                "title": title,
                "description": f"{goal} 通过调节输入转速与转角，观察各构件运动，采集输出角位移与连杆点轨迹数据。",
                "experiment_type": "kinematics",
                "difficulty": "intermediate",
                "config": _kinematics_config(
                    aid,
                    goal,
                    principle,
                    _playback_plus_rpm(5, 80, 5, 25 if asset_name == "曲柄摇杆机构" else 30),
                    [{"key": "driver_angle", "label": "输入曲柄转角", "unit": "deg", "source": "driver_angle"}, *outputs],
                    preds,
                    analyses,
                    [
                        "先在「实验预测」中提交预测答案。",
                        "调节输入转速并开始播放，观察主动曲柄、连杆与从动件的运动关系。",
                        "改变曲柄转角定位，读取输出角位移与连杆点坐标。",
                        "查看输入转角—输出响应曲线，比较不同机构的运动特征。",
                        "记录观察并完成实验分析后提交。",
                    ],
                    [
                        "播放/暂停/复位与转角定位均由浏览器端约束图求解器实时计算。",
                        "现有 GLB 模型的几何尺寸固定，因此不开放几何参数调整。",
                    ],
                    difficulty="intermediate",
                ),
            }
        )

    planetary = asset_ids.get("行星齿轮机构")
    if planetary:
        items.append(
            {
                "asset_id": planetary,
                "asset_name": "行星齿轮机构",
                "title": "行星齿轮传动比分析实验",
                "description": "调节太阳轮输入转速，读取太阳轮、行星架与行星轮相对转速，验证行星齿轮系的传动比与转向关系。",
                "experiment_type": "transmission",
                "difficulty": "advanced",
                "config": _transmission_config(
                    planetary,
                    "明确太阳轮、行星轮、内齿圈、行星架、固定构件、输入与输出；掌握行星齿轮系传动比与转向的判断方法。",
                    "行星齿轮机构由太阳轮（40 齿，输入）、三个行星轮（20 齿）、内齿圈（80 齿，固定）和行星架（输出）组成。按 Manifest 声明转速：太阳轮 60 r/min，行星架 20 r/min（同向），行星轮相对行星架自转 -60 r/min；满足 (n太 − n架)/(n圈 − n架) = −z圈/z太 = −2。本实验为运动关系演示，不做逐齿接触、摩擦或动力学仿真。",
                    "gear2",
                    ["gear2", "holder", "gear1"],
                    [
                        {"key": "sun_rpm", "label": "太阳轮转速", "unit": "r/min", "source": "motion_rpm", "node": "gear2"},
                        {"key": "carrier_rpm", "label": "行星架转速", "unit": "r/min", "source": "motion_rpm", "node": "holder"},
                        {"key": "planet_rel_rpm", "label": "行星轮相对行星架自转转速", "unit": "r/min", "source": "motion_rpm", "node": "gear1"},
                        {"key": "driver_angle", "label": "太阳轮转角", "unit": "deg", "source": "driver_angle"},
                    ],
                    [
                        _choice_q("fixed_member", "本行星齿轮机构中固定不动的构件是？", ["太阳轮", "行星架", "内齿圈", "行星轮"], "内齿圈", 20),
                        _num_q("ratio_pred", "若太阳轮输入 60 r/min，行星架输出约为多少 r/min？", 20, 0.5, "r/min", 20),
                    ],
                    [
                        _num_q("carrier_120", "太阳轮输入改为 120 r/min 时，行星架转速约为多少 r/min？", 40, 0.5, "r/min", 25),
                        _num_q("planet_rel_120", "太阳轮输入 120 r/min 时，行星轮相对行星架自转转速为多少 r/min？", -120, 1, "r/min", 20),
                        _text_q("direction", "说明太阳轮与行星架转向是否相同，并写出传动比计算过程。", 20),
                    ],
                    [
                        "在「实验预测」中判断固定构件与行星架转速。",
                        "调节输入转速并开始播放，观察太阳轮、行星轮与行星架运动。",
                        "读取太阳轮、行星架、行星轮相对转速并记录。",
                        "将输入转速调为默认值的 2 倍，核对各输出转速是否同比例变化。",
                        "结合传动比公式完成分析并提交。",
                    ],
                    [
                        "输出转速由 manifest.motions 的声明转速按输入转速比例缩放，随后台不参与逐帧计算。",
                        "太阳轮轴、行星轮销轴随对应构件转动；模型不模拟真实齿面接触。",
                    ],
                ),
            }
        )

    bevel = asset_ids.get("圆柱齿轮与锥齿轮传动")
    if bevel:
        items.append(
            {
                "asset_id": bevel,
                "asset_name": "圆柱齿轮与锥齿轮传动",
                "title": "圆柱齿轮与锥齿轮传动关系实验",
                "description": "调节输入转速，读取直齿圆柱齿轮与直齿锥齿轮的转速与转向，分析传动比。",
                "experiment_type": "transmission",
                "difficulty": "intermediate",
                "config": _transmission_config(
                    bevel,
                    "掌握外啮合圆柱齿轮与锥齿轮传动的转向判断和传动比计算方法。",
                    "按 Manifest 声明：20 齿直齿圆柱齿轮 60 r/min，40 齿直齿圆柱齿轮 -30 r/min（传动比 i = -z2/z1 = -2，转向相反）；锥齿轮副 48 齿与 48 齿均以 60 r/min 转动（i = 1）。两对齿轮轴线不同，分别判断转向。",
                    "spur_gear_20t",
                    ["spur_gear_20t", "spur_gear_40t", "straight_bevel_pinion_48t", "straight_bevel_gear_48t"],
                    [
                        {"key": "spur20_rpm", "label": "20 齿圆柱齿轮转速", "unit": "r/min", "source": "motion_rpm", "node": "spur_gear_20t"},
                        {"key": "spur40_rpm", "label": "40 齿圆柱齿轮转速", "unit": "r/min", "source": "motion_rpm", "node": "spur_gear_40t"},
                        {"key": "bevel48_rpm", "label": "锥齿轮（从动）转速", "unit": "r/min", "source": "motion_rpm", "node": "straight_bevel_gear_48t"},
                    ],
                    [
                        _num_q("spur_ratio", "圆柱齿轮副的传动比 i12 = n1/n2 为多少（注意转向符号）？", -2, 0.05, "", 20),
                    ],
                    [
                        _num_q("spur40_at_120", "20 齿圆柱齿轮输入改为 120 r/min 时，40 齿齿轮转速为多少 r/min？", -60, 0.5, "r/min", 25),
                        _num_q("bevel_at_120", "输入改为 120 r/min 时，48 齿从动锥齿轮转速为多少 r/min？", 120, 0.5, "r/min", 20),
                        _text_q("direction_compare", "比较圆柱齿轮副与锥齿轮副的转向关系，并说明理由。", 25),
                    ],
                    [
                        "先提交实验预测。",
                        "调节输入转速并开始播放，观察两对齿轮的转动方向。",
                        "读取两个圆柱齿轮与锥齿轮的转速，计算传动比。",
                        "改变输入转速，确认各输出转速按比例变化。",
                        "完成实验分析与提交。",
                    ],
                    [
                        "运动按 Manifest 声明转速驱动，属于运动关系演示，不是齿面接触或动力学仿真。",
                    ],
                ),
            }
        )

    worm = asset_ids.get("蜗轮蜗杆传动")
    if worm:
        items.append(
            {
                "asset_id": worm,
                "asset_name": "蜗轮蜗杆传动",
                "title": "蜗轮蜗杆传动关系实验",
                "description": "调节蜗杆输入转速，读取蜗轮转速与转向，理解蜗杆传动的大传动比与反向特征。",
                "experiment_type": "transmission",
                "difficulty": "intermediate",
                "config": _transmission_config(
                    worm,
                    "理解蜗杆传动的传动比、转向关系与运动特点。",
                    "按 Manifest 声明：蜗杆 30 r/min，蜗轮 -1 r/min（转向相反），传动比大小 30:1；蜗杆与蜗轮轴线垂直交错。本模型按声明转速做运动关系演示，不做摩擦、自锁或效率动力学计算。",
                    "蜗杆",
                    ["蜗杆", "蜗轮"],
                    [
                        {"key": "worm_rpm", "label": "蜗杆转速", "unit": "r/min", "source": "motion_rpm", "node": "蜗杆"},
                        {"key": "wheel_rpm", "label": "蜗轮转速", "unit": "r/min", "source": "motion_rpm", "node": "蜗轮"},
                    ],
                    [
                        _num_q("worm_ratio", "蜗杆输入 30 r/min、蜗轮输出 -1 r/min 时，传动比 n蜗杆/n蜗轮是多少？", -30, 0.2, "", 20),
                    ],
                    [
                        _num_q("wheel_at_60", "蜗杆输入改为 60 r/min 时，蜗轮转速为多少 r/min？", -2, 0.05, "r/min", 25),
                        _text_q("worm_feature", "说明蜗杆传动在转向和传动比方面的特征。", 25),
                    ],
                    [
                        "先完成实验预测。",
                        "调节输入转速并开始播放，比较蜗杆与蜗轮的转速和转向。",
                        "读取蜗杆/蜗轮转速并计算传动比。",
                        "增大输入转速，核对输出转速变化倍数。",
                        "完成分析并提交。",
                    ],
                    [
                        "蜗杆与蜗轮轴线垂直，输出转速来自 Manifest 明确声明的运动转速。",
                    ],
                ),
            }
        )

    return items


__all__ = [
    "CRANK_SLIDER_NAME",
    "build_builtin_experiments",
    "build_crank_slider_manifest",
]
