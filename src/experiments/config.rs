use std::collections::{HashMap, HashSet};

use serde::Serialize;
use serde_json::{json, Map, Value};

use crate::assets::manifest::validate_kinematics_structure;

pub const CONFIG_VERSION: i64 = 1;
const EXPERIMENT_TYPES: &[&str] = &["kinematics", "transmission"];
const MOTION_SYSTEMS: &[&str] = &["kinematics", "motions", "none"];
const DIFFICULTIES: &[&str] = &["basic", "intermediate", "advanced"];
const SUPPORTED_CONSTRAINTS: &[&str] = &[
    "revolute",
    "prismatic",
    "distance",
    "gear",
    "belt",
    "screw",
    "cam",
    "fixed",
];
const PARAM_BINDINGS: &[&str] = &[
    "driver.rpm",
    "driver.angle",
    "driver.direction",
    "playback.speed",
    "geometry.crank_length",
    "geometry.rod_length",
    "geometry.slider_width",
    "geometry.slider_height",
    "geometry.slider_length",
];
const OUTPUT_SOURCES: &[&str] = &[
    "driver_angle",
    "point_x",
    "point_y",
    "body_rotation",
    "motion_rpm",
    "motion_angle",
];
const QUESTION_TYPES: &[&str] = &["number", "choice", "text"];

#[derive(Debug, Clone, Serialize)]
pub struct ValidationReport {
    pub valid: bool,
    pub errors: Vec<String>,
    pub warnings: Vec<String>,
    pub stats: Value,
}

pub fn is_valid_key(key: &str) -> bool {
    let mut chars = key.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    if !first.is_ascii_lowercase() {
        return false;
    }
    let len = key.chars().count();
    if !(2..=41).contains(&len) {
        return false;
    }
    chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
}

pub fn is_experiment_type(value: &str) -> bool {
    EXPERIMENT_TYPES.contains(&value)
}

pub fn is_difficulty(value: &str) -> bool {
    DIFFICULTIES.contains(&value)
}

fn num(value: Option<&Value>) -> Option<f64> {
    let value = value?;
    match value {
        Value::Number(n) => {
            let v = n.as_f64()?;
            if v.is_finite() {
                Some(v)
            } else {
                None
            }
        }
        _ => None,
    }
}

fn truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().map(|v| v != 0.0).unwrap_or(false),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(m)) => !m.is_empty(),
    }
}

pub fn crank_slider_geometry_error(crank: Option<f64>, rod: Option<f64>) -> Option<String> {
    let (Some(crank), Some(rod)) = (crank, rod) else {
        return Some("曲柄长度与连杆长度必须为有效数字".to_string());
    };
    if crank <= 0.0 || rod <= 0.0 {
        return Some("曲柄长度与连杆长度必须为正数".to_string());
    }
    if rod <= crank + 1e-6 {
        return Some(
            "当前连杆长度和曲柄长度组合无法形成有效的完整运动周期（需连杆长度 > 曲柄长度）"
                .to_string(),
        );
    }
    None
}

pub fn normalize_config(
    asset_id: i64,
    experiment_type: &str,
    difficulty: &str,
    config: &Value,
) -> Result<Value, String> {
    let Some(obj) = config.as_object() else {
        return Err("实验配置必须是 JSON 对象".to_string());
    };
    let mut out = obj.clone();
    out.insert("version".into(), json!(CONFIG_VERSION));
    out.insert("experiment_type".into(), json!(experiment_type));
    out.insert("asset_id".into(), json!(asset_id));
    out.insert("difficulty".into(), json!(difficulty));
    Ok(Value::Object(out))
}

/// Student-facing config: remove answer keys (`expected`/`tolerance`),
/// scoring/evaluation details and any non-whitelisted question fields.
pub fn config_for_student(config: &Value) -> Value {
    let Some(obj) = config.as_object() else {
        return json!({});
    };
    let mut out = obj.clone();
    out.remove("evaluation");
    if let Some(questions) = out.get_mut("questions").and_then(|v| v.as_object_mut()) {
        for group in ["prediction", "analysis"] {
            if let Some(items) = questions.get_mut(group).and_then(|v| v.as_array_mut()) {
                for item in items.iter_mut() {
                    if let Some(q) = item.as_object() {
                        let mut trimmed = Map::new();
                        for key in ["key", "prompt", "type", "options", "unit", "points"] {
                            if let Some(value) = q.get(key) {
                                trimmed.insert(key.to_string(), value.clone());
                            }
                        }
                        *item = Value::Object(trimmed);
                    }
                }
            }
        }
    }
    Value::Object(out)
}

fn motion_map(manifest: &Value) -> HashMap<String, Value> {
    let mut map = HashMap::new();
    if let Some(items) = manifest.get("motions").and_then(|v| v.as_array()) {
        for item in items {
            if let Some(obj) = item.as_object() {
                if let Some(node) = obj.get("node").and_then(|v| v.as_str()) {
                    if !node.is_empty() {
                        map.entry(node.to_string()).or_insert_with(|| item.clone());
                    }
                }
            }
        }
    }
    map
}

fn check_kinematics_manifest_extra(manifest: &Value, errors: &mut Vec<String>) -> bool {
    let Some(spec) = manifest.get("kinematics").and_then(|v| v.as_object()) else {
        errors.push("运动学实验要求 manifest 含 kinematics 约束图".to_string());
        return false;
    };
    let structure_errors = validate_kinematics_structure(manifest);
    let had_structure_errors = !structure_errors.is_empty();
    errors.extend(structure_errors);

    let bodies = spec
        .get("bodies")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let constraints = spec
        .get("constraints")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let drivers = spec
        .get("drivers")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let mut body_ids: HashSet<String> = HashSet::new();
    let mut ground: HashSet<String> = HashSet::new();
    for body in &bodies {
        if let Some(obj) = body.as_object() {
            if let Some(id) = obj.get("id").and_then(|v| v.as_str()) {
                body_ids.insert(id.to_string());
                if obj.get("ground").and_then(|v| v.as_bool()).unwrap_or(false) {
                    ground.insert(id.to_string());
                }
            }
        }
    }
    let fixed: HashSet<String> = constraints
        .iter()
        .filter_map(|c| {
            let obj = c.as_object()?;
            if obj.get("type").and_then(|v| v.as_str()) == Some("fixed") {
                obj.get("body")
                    .and_then(|v| v.as_str())
                    .map(|s| s.to_string())
            } else {
                None
            }
        })
        .collect();

    if drivers.len() != 1 {
        errors.push("kinematics.drivers 必须且只能有一个驱动（多驱动/差动暂不支持）".to_string());
    }
    if let Some(driver) = drivers.first() {
        if let Some(obj) = driver.as_object() {
            let body = obj.get("body").and_then(|v| v.as_str()).unwrap_or("");
            if !body_ids.contains(body) {
                errors.push(format!("驱动引用了不存在的构件「{body}」"));
            } else if ground.contains(body) || fixed.contains(body) {
                errors.push(format!("驱动构件「{body}」是机架或固定件，无法驱动"));
            }
            if obj.get("type").and_then(|v| v.as_str()) != Some("angle") {
                errors.push("运动学实验仅支持 angle 角度驱动".to_string());
            } else {
                let rpm = num(obj.get("rpm"));
                if rpm.map(|v| v <= 0.0).unwrap_or(true) {
                    errors.push("角度驱动 rpm 必须为正数".to_string());
                }
            }
        } else {
            errors.push("kinematics.drivers[0] 必须是对象".to_string());
        }
    }

    let movable: Vec<&String> = body_ids
        .iter()
        .filter(|id| !ground.contains(*id) && !fixed.contains(*id))
        .collect();
    if movable.is_empty() {
        errors.push("机构没有可动构件".to_string());
    }
    let mut rows = 0i64;
    for c in &constraints {
        if let Some(obj) = c.as_object() {
            match obj.get("type").and_then(|v| v.as_str()) {
                Some("revolute") | Some("prismatic") => rows += 2,
                Some("distance") | Some("gear") | Some("belt") | Some("screw") | Some("cam") => {
                    rows += 1
                }
                _ => {}
            }
        }
    }
    let dof = (movable.len() as i64) * 3 - (rows + drivers.len() as i64);
    if dof > 0 {
        errors.push(format!("机构约束不足（自由度 {dof}），运动不唯一"));
    }
    !had_structure_errors
}

pub fn validate_experiment_config(
    config: &Value,
    manifest: &Value,
    asset_id: Option<i64>,
    asset_status: Option<&str>,
    asset_glb_path: &str,
    require_asset_ready: bool,
) -> ValidationReport {
    let mut errors: Vec<String> = Vec::new();
    let mut warnings: Vec<String> = Vec::new();
    let mut stats = Map::new();

    let Some(config_obj) = config.as_object() else {
        return ValidationReport {
            valid: false,
            errors: vec!["实验配置必须是 JSON 对象".to_string()],
            warnings: Vec::new(),
            stats: json!({}),
        };
    };

    const TOP_KEYS: &[&str] = &[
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
    ];
    let mut extra: Vec<&str> = config_obj
        .keys()
        .map(|s| s.as_str())
        .filter(|k| !TOP_KEYS.contains(k))
        .collect();
    extra.sort_unstable();
    if !extra.is_empty() {
        errors.push(format!(
            "配置包含不允许的字段：{}（禁止脚本或未知扩展字段）",
            extra.join(", ")
        ));
    }
    if config_obj.get("version").and_then(|v| v.as_i64()) != Some(CONFIG_VERSION) {
        errors.push(format!("配置 version 必须为 {CONFIG_VERSION}"));
    }
    let exp_type = config_obj
        .get("experiment_type")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if !is_experiment_type(exp_type) {
        errors.push("experiment_type 必须是 kinematics/transmission".to_string());
    }
    if let Some(expected_asset) = asset_id {
        if let Some(configured) = config_obj.get("asset_id") {
            if configured.as_i64() != Some(expected_asset) {
                errors.push("config.asset_id 与实验关联的三维资产不一致".to_string());
            }
        }
    }
    let difficulty = config_obj
        .get("difficulty")
        .and_then(|v| v.as_str())
        .unwrap_or("basic");
    if !is_difficulty(difficulty) {
        errors.push("difficulty 必须是 basic/intermediate/advanced".to_string());
    }

    let binding = config_obj
        .get("model_binding")
        .and_then(|v| v.as_object())
        .cloned()
        .unwrap_or_else(|| {
            errors.push("model_binding 必须是对象".to_string());
            Map::new()
        });
    let extra_binding: Vec<&str> = binding
        .keys()
        .map(|s| s.as_str())
        .filter(|k| {
            ![
                "motion_system",
                "driver_node",
                "output_nodes",
                "geometry_adapter",
            ]
            .contains(k)
        })
        .collect();
    if !extra_binding.is_empty() {
        errors.push(format!(
            "model_binding 包含不允许的字段：{}",
            extra_binding.join(", ")
        ));
    }
    let motion_system = binding
        .get("motion_system")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if !MOTION_SYSTEMS.contains(&motion_system) {
        errors.push("model_binding.motion_system 必须是 kinematics/motions/none".to_string());
    }
    let geometry_adapter = match binding.get("geometry_adapter") {
        None | Some(Value::Null) => None,
        Some(Value::String(s))
            if matches!(
                s.as_str(),
                "crank_slider" | "four_bar" | "parallelogram"
            ) =>
        {
            Some(s.as_str())
        }
        Some(_) => {
            errors.push(
                "model_binding.geometry_adapter 仅支持 crank_slider / four_bar / parallelogram"
                    .to_string(),
            );
            None
        }
    };
    let manifest_geometry = manifest.get("geometry").and_then(|v| v.as_object());
    let manifest_adapter = manifest_geometry
        .and_then(|g| g.get("adapter"))
        .and_then(|v| v.as_str());
    let effective_adapter = geometry_adapter.or(manifest_adapter);
    if let (Some(configured), Some(declared)) = (geometry_adapter, manifest_adapter) {
        if configured != declared {
            errors.push(format!(
                "model_binding.geometry_adapter 与 manifest.geometry.adapter 不一致（{configured} / {declared}）"
            ));
        }
    }
    let geometry_parameter_keys: HashSet<String> = manifest_geometry
        .and_then(|g| g.get("parameters"))
        .and_then(|v| v.as_array())
        .map(|items| {
            items
                .iter()
                .filter_map(|item| item.get("key").and_then(|v| v.as_str()))
                .map(|key| key.to_string())
                .collect()
        })
        .unwrap_or_default();

    let manifest_is_object = manifest.is_object();
    if !manifest_is_object || manifest.as_object().map(|m| m.is_empty()).unwrap_or(true) {
        errors.push("关联三维资产缺少有效 manifest".to_string());
    }
    let empty_manifest = json!({});
    let manifest_ref = if manifest_is_object {
        manifest
    } else {
        &empty_manifest
    };
    let motions_value = manifest_ref.get("motions").and_then(|v| v.as_array());
    let motions_empty = motions_value.map(|a| a.is_empty()).unwrap_or(true);
    if require_asset_ready {
        if asset_status != Some("published") {
            errors.push("关联三维资产未发布（仅已发布资产可用于发布实验）".to_string());
        }
        if !asset_glb_path.trim().is_empty() {
            if manifest_ref.get("dimensions_mm").is_none()
                && manifest_ref.get("scale_to_unit").is_none()
            {
                errors.push(
                    "GLB 资产 manifest 缺少 dimensions_mm / scale_to_unit，运动学无法换算"
                        .to_string(),
                );
            }
        } else {
            match manifest_ref.get("primitive") {
                Some(Value::Object(primitive)) => {
                    if primitive.get("unit").and_then(|v| v.as_str()) != Some("mm") {
                        errors.push("primitive.unit 必须为 mm".to_string());
                    }
                }
                _ => errors.push("无 GLB 的参数化资产必须提供 primitive 定义".to_string()),
            }
        }
    }

    // Static GLB/primitive geometry consistency: manifest.geometry must agree with its
    // own kinematics source points and declared parameter ranges/defaults.
    if let Some(geometry) = manifest_ref.get("geometry") {
        let geometry_errors = crate::assets::manifest::validate_geometry_manifest(manifest_ref);
        for error in geometry_errors {
            errors.push(format!("manifest.geometry 校验失败：{error}"));
        }
        let _ = geometry;
    }

    let mut kinematics_structure_ok = false;
    match motion_system {
        "kinematics" => {
            if truthy(manifest_ref.get("motions")) {
                warnings.push(
                    "该资产同时声明了 motions；运动学实验运行时只使用 kinematics 约束图"
                        .to_string(),
                );
            }
            kinematics_structure_ok = check_kinematics_manifest_extra(manifest_ref, &mut errors);
            let bodies_len = manifest_ref
                .get("kinematics")
                .and_then(|v| v.get("bodies"))
                .and_then(|v| v.as_array())
                .map(|a| a.len())
                .unwrap_or(0);
            stats.insert("motion_system".into(), json!("kinematics"));
            stats.insert("bodies".into(), json!(bodies_len));
            stats.insert(
                "has_angle_driver".into(),
                json!(manifest_ref
                    .get("kinematics")
                    .and_then(|v| v.get("drivers"))
                    .and_then(|v| v.as_array())
                    .map(|a| !a.is_empty())
                    .unwrap_or(false)),
            );
        }
        "motions" => {
            if truthy(manifest_ref.get("kinematics")) {
                errors.push(
                    "motions 声明式运动资产不得同时带 kinematics（两套机制不能混用）".to_string(),
                );
            }
            if motions_empty {
                errors.push("motions 实验要求 manifest.motions 非空".to_string());
            }
            let mmap = motion_map(manifest_ref);
            let driver_node = binding.get("driver_node").and_then(|v| v.as_str());
            match driver_node {
                Some(node) if mmap.contains_key(node) => {
                    let rpm = mmap
                        .get(node)
                        .and_then(|v| v.get("rpm"))
                        .and_then(|v| v.as_f64());
                    if rpm.map(|v| !v.is_finite() || v == 0.0).unwrap_or(true) {
                        errors.push(format!("驱动节点「{node}」的声明转速无效"));
                    }
                }
                _ => errors.push(
                    "model_binding.driver_node 必须是 manifest.motions 中存在的运动节点"
                        .to_string(),
                ),
            }
            if let Some(out_nodes) = binding.get("output_nodes") {
                if !out_nodes.is_null() {
                    match out_nodes.as_array() {
                        None => {
                            errors.push("model_binding.output_nodes 必须是节点名数组".to_string())
                        }
                        Some(items) => {
                            for node in items {
                                let Some(name) = node.as_str() else {
                                    errors.push(
                                        "model_binding.output_nodes 必须是节点名数组".to_string(),
                                    );
                                    continue;
                                };
                                if !mmap.contains_key(name) {
                                    errors.push(format!(
                                        "model_binding.output_nodes 包含未声明运动的节点「{name}」"
                                    ));
                                }
                            }
                        }
                    }
                }
            }
            if effective_adapter.is_some() {
                errors.push("motions 资产不支持几何参数化重建".to_string());
            }
            warnings.push(
                "motions 为运动关系演示（按声明转速驱动节点），不做逐齿接触/摩擦/动力学仿真"
                    .to_string(),
            );
            stats.insert("motion_system".into(), json!("motions"));
            stats.insert("motion_nodes".into(), json!(mmap.len()));
        }
        "none" => {
            if !motions_empty || truthy(manifest_ref.get("kinematics")) {
                warnings.push("资产带运动声明，但实验未启用运动系统".to_string());
            }
            stats.insert("motion_system".into(), json!("none"));
        }
        _ => {}
    }

    // Parameters
    let parameters: Vec<Value> = config_obj
        .get("parameters")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_else(|| {
            errors.push("parameters 至少需要一个参数".to_string());
            Vec::new()
        });
    if parameters.is_empty() && !errors.iter().any(|e| e.starts_with("parameters 至少")) {
        errors.push("parameters 至少需要一个参数".to_string());
    }
    if parameters.len() > 12 {
        errors.push("parameters 不能超过 12 个".to_string());
    }
    let mut seen_keys: HashSet<String> = HashSet::new();
    let mut seen_bindings: HashMap<String, String> = HashMap::new();
    let mut param_map: HashMap<String, Value> = HashMap::new();
    for (index, item) in parameters.iter().enumerate() {
        let where_label = format!("parameters[{index}]");
        let Some(obj) = item.as_object() else {
            errors.push(format!("{where_label} 必须是对象"));
            continue;
        };
        let allowed = [
            "key", "label", "unit", "type", "min", "max", "step", "default", "binding",
        ];
        let extra_param: Vec<&str> = obj
            .keys()
            .map(|s| s.as_str())
            .filter(|k| !allowed.contains(k))
            .collect();
        if !extra_param.is_empty() {
            errors.push(format!(
                "{where_label} 包含不允许的字段：{}",
                extra_param.join(", ")
            ));
        }
        let Some(key) = obj.get("key").and_then(|v| v.as_str()) else {
            errors.push(format!("{where_label}.key 必须是小写字母/数字/下划线"));
            continue;
        };
        if !is_valid_key(key) {
            errors.push(format!("{where_label}.key 必须是小写字母/数字/下划线"));
            continue;
        }
        if !seen_keys.insert(key.to_string()) {
            errors.push(format!("参数 key 重复：{key}"));
        }
        if obj
            .get("label")
            .and_then(|v| v.as_str())
            .map(|s| s.trim().is_empty())
            .unwrap_or(true)
        {
            errors.push(format!("参数 {key} 缺少 label"));
        }
        if let Some(unit) = obj.get("unit") {
            if !unit.is_string() {
                errors.push(format!("参数 {key} 的 unit 必须是字符串"));
            }
        }
        if obj.get("type").and_then(|v| v.as_str()) != Some("number") {
            errors.push(format!("参数 {key} 仅支持 number 类型"));
        }
        let binding_key = obj.get("binding").and_then(|v| v.as_str());
        let mut valid_binding: Option<&str> = None;
        match binding_key {
            Some(b) if PARAM_BINDINGS.contains(&b) => {
                if let Some(prev) = seen_bindings.get(b) {
                    errors.push(format!("绑定 {b} 被参数 {prev} 与 {key} 重复占用"));
                }
                seen_bindings.insert(b.to_string(), key.to_string());
                valid_binding = Some(b);
            }
            Some(b) if b.starts_with("geometry.") => {
                let geometry_key = b.trim_start_matches("geometry.");
                if !geometry_parameter_keys.contains(geometry_key) {
                    errors.push(format!(
                        "参数 {key} 的绑定「{b}」不在 manifest.geometry.parameters 中"
                    ));
                } else {
                    if let Some(prev) = seen_bindings.get(b) {
                        errors.push(format!("绑定 {b} 被参数 {prev} 与 {key} 重复占用"));
                    }
                    seen_bindings.insert(b.to_string(), key.to_string());
                    valid_binding = Some(b);
                }
            }
            other => errors.push(format!(
                "参数 {key} 的绑定「{}」不在白名单内",
                other.unwrap_or("")
            )),
        }
        let minimum = num(obj.get("min"));
        let maximum = num(obj.get("max"));
        let default = num(obj.get("default"));
        let step = num(obj.get("step"));
        let (Some(minimum), Some(maximum), Some(default), Some(step)) =
            (minimum, maximum, default, step)
        else {
            errors.push(format!("参数 {key} 的 min/max/default/step 必须为有限数字"));
            continue;
        };
        if minimum >= maximum {
            errors.push(format!("参数 {key} 的范围无效：min 必须小于 max"));
        }
        if step <= 0.0 {
            errors.push(format!("参数 {key} 的 step 必须大于 0"));
        }
        if default < minimum || default > maximum {
            errors.push(format!("参数 {key} 的 default 超出 [min, max] 范围"));
        }
        if let Some(b) = valid_binding {
            if b.starts_with("geometry.") && effective_adapter.is_none() {
                errors.push(format!(
                    "参数 {key} 绑定了几何参数，但当前资产/配置不支持几何参数化"
                ));
            }
            if b.starts_with("geometry.") {
                let geometry_key = b.trim_start_matches("geometry.");
                let declared = manifest_geometry
                    .and_then(|g| g.get("parameters"))
                    .and_then(|v| v.as_array())
                    .and_then(|items| {
                        items.iter().find(|item| {
                            item.get("key").and_then(|v| v.as_str()) == Some(geometry_key)
                        })
                    });
                if let Some(declared) = declared {
                    let declared_min = num(declared.get("min")).unwrap_or(minimum);
                    let declared_max = num(declared.get("max")).unwrap_or(maximum);
                    let declared_default = num(declared.get("default"));
                    if minimum < declared_min - 1e-9 || maximum > declared_max + 1e-9 {
                        errors.push(format!(
                            "参数 {key} 的范围超出 manifest.geometry 声明的安全范围 {declared_min}~{declared_max}"
                        ));
                    }
                    if let Some(declared_default) = declared_default {
                        if (default - declared_default).abs() > 1e-6 {
                            errors.push(format!(
                                "参数 {key} 的默认值必须与 manifest.geometry 声明一致（{declared_default}）"
                            ));
                        }
                    }
                }
            }
            if b == "driver.rpm" && default > 0.0 && minimum < 0.0 {
                errors.push(format!(
                    "参数 {key}（输入转速）范围应保持非负或明确零位，min 不能为负"
                ));
            }
            if b == "driver.direction" {
                if minimum > -1.0 || maximum < 1.0 {
                    errors.push(format!("参数 {key}（方向）范围必须同时包含 -1 与 1"));
                }
                if default != -1.0 && default != 1.0 {
                    errors.push(format!("参数 {key}（方向）默认值必须为 1 或 -1"));
                }
            }
            if b == "playback.speed" && minimum <= 0.0 {
                errors.push(format!("参数 {key}（播放速度）必须大于 0"));
            }
            if b == "driver.angle" {
                if minimum < 0.0 || maximum > 360.0 {
                    errors.push(format!("参数 {key}（驱动角）范围应在 0~360°"));
                }
                if motion_system == "motions" && !motions_empty {
                    errors.push(format!("参数 {key}：motions 运动系统不支持按角度定位"));
                }
            }
        }
        let mut cleaned = obj.clone();
        cleaned.insert("min".into(), json!(minimum));
        cleaned.insert("max".into(), json!(maximum));
        cleaned.insert("default".into(), json!(default));
        cleaned.insert("step".into(), json!(step));
        cleaned.insert(
            "unit".into(),
            json!(obj.get("unit").and_then(|v| v.as_str()).unwrap_or("")),
        );
        param_map.insert(key.to_string(), Value::Object(cleaned));
    }
    if motion_system == "motions" && !seen_bindings.contains_key("driver.rpm") {
        errors.push("motions 实验必须配置绑定为 driver.rpm 的输入转速参数".to_string());
    }
    if effective_adapter == Some("crank_slider") {
        if !matches!(manifest_ref.get("primitive"), Some(Value::Object(_))) {
            errors.push("crank_slider 几何参数化要求资产为 primitive 参数化模型".to_string());
        }
        if !seen_bindings.contains_key("geometry.crank_length")
            || !seen_bindings.contains_key("geometry.rod_length")
        {
            errors.push(
                "曲柄滑块几何参数化必须配置 geometry.crank_length 与 geometry.rod_length 参数"
                    .to_string(),
            );
        } else {
            let crank_p = param_map
                .get(
                    seen_bindings
                        .get("geometry.crank_length")
                        .map(|s| s.as_str())
                        .unwrap_or(""),
                )
                .and_then(|v| v.as_object());
            let rod_p = param_map
                .get(
                    seen_bindings
                        .get("geometry.rod_length")
                        .map(|s| s.as_str())
                        .unwrap_or(""),
                )
                .and_then(|v| v.as_object());
            if let (Some(crank_p), Some(rod_p)) = (crank_p, rod_p) {
                if num(crank_p.get("min")).unwrap_or(0.0) < 20.0
                    || num(crank_p.get("max")).unwrap_or(0.0) > 400.0
                {
                    errors.push("曲柄长度范围应在 20~400 mm".to_string());
                }
                if num(rod_p.get("min")).unwrap_or(0.0) < 40.0
                    || num(rod_p.get("max")).unwrap_or(0.0) > 1200.0
                {
                    errors.push("连杆长度范围应在 40~1200 mm".to_string());
                }
                if let Some(geo_error) = crank_slider_geometry_error(
                    num(crank_p.get("default")),
                    num(rod_p.get("default")),
                ) {
                    errors.push(geo_error);
                }
            }
            for bkey in [
                "geometry.slider_width",
                "geometry.slider_height",
                "geometry.slider_length",
            ] {
                if let Some(param_key) = seen_bindings.get(bkey) {
                    if let Some(item) = param_map.get(param_key).and_then(|v| v.as_object()) {
                        if num(item.get("min")).unwrap_or(0.0) < 10.0
                            || num(item.get("max")).unwrap_or(0.0) > 300.0
                        {
                            errors.push(format!(
                                "{} 范围应在 10~300 mm",
                                item.get("label").and_then(|v| v.as_str()).unwrap_or(bkey)
                            ));
                        }
                    }
                }
            }
        }
    }
    if effective_adapter == Some("four_bar") {
        let links_ok = manifest_geometry
            .and_then(|g| g.get("links"))
            .and_then(|v| v.as_array())
            .map(|links| links.len() == 3)
            .unwrap_or(false);
        if !links_ok {
            errors.push("four_bar 几何参数化要求 manifest.geometry.links 包含三根杆".to_string());
        }
        if asset_glb_path.trim().is_empty()
            && !matches!(manifest_ref.get("primitive"), Some(Value::Object(_)))
        {
            errors.push("four_bar 几何参数化要求 GLB 资产或参数化 primitive".to_string());
        }
    }
    if effective_adapter == Some("parallelogram")
        && !matches!(manifest_ref.get("primitive"), Some(Value::Object(_)))
    {
        errors.push("parallelogram 几何参数化要求参数化 primitive 资产".to_string());
    }

    // Outputs
    let outputs: Vec<Value> = config_obj
        .get("outputs")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_else(|| {
            errors.push("outputs 至少需要一个输出".to_string());
            Vec::new()
        });
    if outputs.is_empty() && !errors.iter().any(|e| e.starts_with("outputs 至少")) {
        errors.push("outputs 至少需要一个输出".to_string());
    }
    if outputs.len() > 8 {
        errors.push("outputs 不能超过 8 个".to_string());
    }
    let mut kin_points: HashSet<String> = HashSet::new();
    let mut kin_bodies: HashSet<String> = HashSet::new();
    let mut kin_driver_ok = false;
    if let Some(kin) = manifest_ref.get("kinematics").and_then(|v| v.as_object()) {
        if let Some(points) = kin.get("points").and_then(|v| v.as_object()) {
            for (body_id, point_map) in points {
                if let Some(pm) = point_map.as_object() {
                    for name in pm.keys() {
                        kin_points.insert(format!("{body_id}.{name}"));
                    }
                }
            }
        }
        if let Some(bodies) = kin.get("bodies").and_then(|v| v.as_array()) {
            for body in bodies {
                if let Some(id) = body.get("id").and_then(|v| v.as_str()) {
                    kin_bodies.insert(id.to_string());
                }
            }
        }
        if let Some(drivers) = kin.get("drivers").and_then(|v| v.as_array()) {
            if let Some(first) = drivers.first().and_then(|v| v.as_object()) {
                kin_driver_ok = first.get("type").and_then(|v| v.as_str()) == Some("angle");
            }
        }
    }
    let mmap = motion_map(manifest_ref);
    let mut seen_outputs: HashSet<String> = HashSet::new();
    for (index, item) in outputs.iter().enumerate() {
        let where_label = format!("outputs[{index}]");
        let Some(obj) = item.as_object() else {
            errors.push(format!("{where_label} 必须是对象"));
            continue;
        };
        let allowed = ["key", "label", "unit", "source", "body", "point", "node"];
        let extra_out: Vec<&str> = obj
            .keys()
            .map(|s| s.as_str())
            .filter(|k| !allowed.contains(k))
            .collect();
        if !extra_out.is_empty() {
            errors.push(format!(
                "{where_label} 包含不允许的字段：{}",
                extra_out.join(", ")
            ));
        }
        let Some(key) = obj.get("key").and_then(|v| v.as_str()) else {
            errors.push(format!("{where_label}.key 必须是小写字母/数字/下划线"));
            continue;
        };
        if !is_valid_key(key) {
            errors.push(format!("{where_label}.key 必须是小写字母/数字/下划线"));
            continue;
        }
        if !seen_outputs.insert(key.to_string()) {
            errors.push(format!("输出 key 重复：{key}"));
        }
        if obj
            .get("label")
            .and_then(|v| v.as_str())
            .map(|s| s.trim().is_empty())
            .unwrap_or(true)
        {
            errors.push(format!("输出 {key} 缺少 label"));
        }
        let source = obj.get("source").and_then(|v| v.as_str()).unwrap_or("");
        if !OUTPUT_SOURCES.contains(&source) {
            errors.push(format!("输出 {key} 的 source「{source}」不在白名单内"));
            continue;
        }
        match motion_system {
            "kinematics" => match source {
                "driver_angle" => {
                    if !kin_driver_ok {
                        errors.push(format!("输出 {key}：资产没有可用的角度驱动"));
                    }
                }
                "point_x" | "point_y" => {
                    let body = obj.get("body").and_then(|v| v.as_str());
                    let point = obj.get("point").and_then(|v| v.as_str());
                    if body.is_none()
                        || point.is_none()
                        || !kin_points.contains(&format!(
                            "{}.{}",
                            body.unwrap_or(""),
                            point.unwrap_or("")
                        ))
                    {
                        errors.push(format!(
                            "输出 {key}：point_x/point_y 需要存在于 kinematics.points 的 body/point"
                        ));
                    }
                }
                "body_rotation" => {
                    let body = obj.get("body").and_then(|v| v.as_str()).unwrap_or("");
                    if !kin_bodies.contains(body) {
                        errors.push(format!(
                            "输出 {key}：body_rotation 的 body 不在 kinematics.bodies 中"
                        ));
                    }
                }
                "motion_rpm" | "motion_angle" => {
                    errors.push(format!(
                        "输出 {key}：kinematics 实验不能读取 motions 节点「{}」",
                        obj.get("node").and_then(|v| v.as_str()).unwrap_or("")
                    ));
                }
                _ => {}
            },
            "motions" => match source {
                "motion_rpm" | "motion_angle" => {
                    let node = obj.get("node").and_then(|v| v.as_str()).unwrap_or("");
                    match mmap.get(node) {
                        None => {
                            errors.push(format!("输出 {key}：节点「{node}」没有 motions 运动声明"))
                        }
                        Some(motion) => {
                            if source == "motion_rpm" {
                                let mtype =
                                    motion.get("type").and_then(|v| v.as_str()).unwrap_or("");
                                if mtype != "rotate" && mtype != "spin" {
                                    errors.push(format!(
                                        "输出 {key}：节点「{node}」不是旋转运动，不能输出 motion_rpm"
                                    ));
                                }
                            }
                        }
                    }
                }
                "driver_angle" => {
                    let driver = binding
                        .get("driver_node")
                        .and_then(|v| v.as_str())
                        .unwrap_or("");
                    if !mmap.contains_key(driver) {
                        errors.push(format!("输出 {key}：motions 实验缺少 driver_node"));
                    }
                }
                other => errors.push(format!("输出 {key}：motions 实验不支持 source={other}")),
            },
            _ => errors.push(format!(
                "输出 {key}：当前实验未启用运动系统，无法输出 {source}"
            )),
        }
    }

    // Sampling
    let sampling = config_obj
        .get("sampling")
        .cloned()
        .unwrap_or_else(|| json!({"angle_step": 2, "full_cycle": true}));
    let mut angle_step = 2.0f64;
    match sampling.as_object() {
        None => errors.push("sampling 必须是对象".to_string()),
        Some(obj) => {
            let extra_sampling: Vec<&str> = obj
                .keys()
                .map(|s| s.as_str())
                .filter(|k| !["angle_step", "full_cycle"].contains(k))
                .collect();
            if !extra_sampling.is_empty() {
                errors.push(format!(
                    "sampling 包含不允许的字段：{}",
                    extra_sampling.join(", ")
                ));
            }
            let step = num(obj.get("angle_step")).unwrap_or(2.0);
            if num(obj.get("angle_step")).is_none() && obj.contains_key("angle_step") {
                errors.push("sampling.angle_step 必须在 0.5~15° 之间".to_string());
            } else if !(0.5..=15.0).contains(&step) {
                errors.push("sampling.angle_step 必须在 0.5~15° 之间".to_string());
            } else {
                let segments = 360.0 / step;
                if (segments - segments.round()).abs() > 1e-6 {
                    errors.push("sampling.angle_step 必须能整除 360°".to_string());
                }
            }
            if step.is_finite() && step > 0.0 {
                angle_step = step;
            }
            if obj.get("full_cycle").and_then(|v| v.as_bool()) != Some(true) {
                errors.push("sampling.full_cycle 必须为 true（完整周期采样）".to_string());
            }
        }
    }

    // Guide is optional. Only a short goal is allowed; principle/steps/instructions
    // were teaching copy duplicated per experiment and are intentionally removed.
    if let Some(guide) = config_obj.get("guide") {
        match guide.as_object() {
            None => errors.push("guide 必须是对象".to_string()),
            Some(guide) => {
                let extra_guide: Vec<&str> = guide
                    .keys()
                    .map(|s| s.as_str())
                    .filter(|k| *k != "goal")
                    .collect();
                if !extra_guide.is_empty() {
                    errors.push(format!(
                        "guide 只允许可选字段 goal，发现：{}",
                        extra_guide.join(", ")
                    ));
                }
                if let Some(goal) = guide.get("goal") {
                    if !goal.is_string() {
                        errors.push("guide.goal 必须是字符串".to_string());
                    }
                }
            }
        }
    }

    // Questions
    let questions_obj = match config_obj.get("questions").and_then(|v| v.as_object()) {
        Some(obj) => obj.clone(),
        None => {
            errors.push("questions 必须是对象（含 prediction / analysis）".to_string());
            Map::new()
        }
    };
    let extra_q: Vec<&str> = questions_obj
        .keys()
        .map(|s| s.as_str())
        .filter(|k| !["prediction", "analysis"].contains(k))
        .collect();
    if !extra_q.is_empty() {
        errors.push(format!(
            "questions 包含不允许的字段：{}",
            extra_q.join(", ")
        ));
    }
    for group_name in ["prediction", "analysis"] {
        let group = questions_obj
            .get(group_name)
            .cloned()
            .unwrap_or_else(|| json!([]));
        let Some(items) = group.as_array() else {
            errors.push(format!("questions.{group_name} 必须是数组"));
            continue;
        };
        if items.len() > 6 {
            errors.push(format!("questions.{group_name} 不能超过 6 题"));
        }
        let mut seen_q: HashSet<String> = HashSet::new();
        for (index, q) in items.iter().enumerate() {
            let where_label = format!("questions.{group_name}[{index}]");
            let Some(qobj) = q.as_object() else {
                errors.push(format!("{where_label} 必须是对象"));
                continue;
            };
            let allowed = [
                "key",
                "prompt",
                "type",
                "options",
                "expected",
                "tolerance",
                "unit",
                "points",
            ];
            let extra: Vec<&str> = qobj
                .keys()
                .map(|s| s.as_str())
                .filter(|k| !allowed.contains(k))
                .collect();
            if !extra.is_empty() {
                errors.push(format!(
                    "{where_label} 包含不允许的字段：{}",
                    extra.join(", ")
                ));
            }
            match qobj.get("key").and_then(|v| v.as_str()) {
                Some(key) if is_valid_key(key) => {
                    if !seen_q.insert(key.to_string()) {
                        errors.push(format!("{where_label}.key 重复：{key}"));
                    }
                }
                _ => errors.push(format!("{where_label}.key 无效")),
            }
            if qobj
                .get("prompt")
                .and_then(|v| v.as_str())
                .map(|s| s.trim().is_empty())
                .unwrap_or(true)
            {
                errors.push(format!("{where_label}.prompt 不能为空"));
            }
            let qtype = qobj.get("type").and_then(|v| v.as_str()).unwrap_or("");
            if !QUESTION_TYPES.contains(&qtype) {
                errors.push(format!("{where_label}.type 必须是 number/choice/text"));
                continue;
            }
            let points = qobj.get("points").and_then(|v| v.as_f64()).unwrap_or(10.0);
            if !points.is_finite() || points <= 0.0 || points > 100.0 {
                errors.push(format!("{where_label}.points 必须在 0~100 之间"));
            }
            if qtype == "number" {
                if num(qobj.get("expected")).is_none() {
                    errors.push(format!("{where_label} 为数值题时必须提供 expected"));
                }
                let tol = match qobj.get("tolerance") {
                    None => 0.0,
                    Some(_) => match num(qobj.get("tolerance")) {
                        Some(v) => v,
                        None => {
                            errors.push(format!("{where_label}.tolerance 必须为非负数字"));
                            0.0
                        }
                    },
                };
                if tol < 0.0 {
                    errors.push(format!("{where_label}.tolerance 必须为非负数字"));
                }
            } else if qtype == "choice" {
                let options_ok = qobj
                    .get("options")
                    .and_then(|v| v.as_array())
                    .map(|arr| {
                        arr.len() >= 2
                            && arr
                                .iter()
                                .all(|o| o.as_str().map(|s| !s.trim().is_empty()).unwrap_or(false))
                    })
                    .unwrap_or(false);
                if !options_ok {
                    errors.push(format!("{where_label} 为选择题时必须提供至少两个选项"));
                }
                if !qobj.get("expected").map(|v| v.is_string()).unwrap_or(false) {
                    errors.push(format!(
                        "{where_label} 为选择题时必须提供 expected（正确选项文本）"
                    ));
                }
            }
        }
    }

    // Evaluation
    match config_obj.get("evaluation").and_then(|v| v.as_object()) {
        None => errors.push("evaluation 必须是对象".to_string()),
        Some(evaluation) => {
            let extra_eval: Vec<&str> = evaluation
                .keys()
                .map(|s| s.as_str())
                .filter(|k| *k != "criteria")
                .collect();
            if !extra_eval.is_empty() {
                errors.push(format!(
                    "evaluation 包含不允许的字段：{}",
                    extra_eval.join(", ")
                ));
            }
            match evaluation.get("criteria").and_then(|v| v.as_array()) {
                None => errors.push("evaluation.criteria 至少需要一个评价标准".to_string()),
                Some(criteria) if criteria.is_empty() => {
                    errors.push("evaluation.criteria 至少需要一个评价标准".to_string());
                }
                Some(criteria) => {
                    let mut seen_c: HashSet<String> = HashSet::new();
                    let mut weight_total = 0.0f64;
                    for (index, c) in criteria.iter().enumerate() {
                        let where_label = format!("evaluation.criteria[{index}]");
                        let Some(cobj) = c.as_object() else {
                            errors.push(format!("{where_label} 必须是对象"));
                            continue;
                        };
                        let allowed = ["key", "label", "weight", "description"];
                        let extra: Vec<&str> = cobj
                            .keys()
                            .map(|s| s.as_str())
                            .filter(|k| !allowed.contains(k))
                            .collect();
                        if !extra.is_empty() {
                            errors.push(format!(
                                "{where_label} 包含不允许的字段：{}",
                                extra.join(", ")
                            ));
                        }
                        match cobj.get("key").and_then(|v| v.as_str()) {
                            Some(key) if is_valid_key(key) => {
                                if !seen_c.insert(key.to_string()) {
                                    errors.push(format!("{where_label}.key 重复：{key}"));
                                }
                            }
                            _ => errors.push(format!("{where_label}.key 无效")),
                        }
                        if cobj
                            .get("label")
                            .and_then(|v| v.as_str())
                            .map(|s| s.trim().is_empty())
                            .unwrap_or(true)
                        {
                            errors.push(format!("{where_label}.label 不能为空"));
                        }
                        match num(cobj.get("weight")) {
                            Some(weight) if weight > 0.0 => weight_total += weight,
                            _ => errors.push(format!("{where_label}.weight 必须为正数")),
                        }
                        if let Some(desc) = cobj.get("description") {
                            if !desc.is_string() {
                                errors.push(format!("{where_label}.description 必须是字符串"));
                            }
                        }
                    }
                    if weight_total <= 0.0 {
                        errors.push("evaluation.criteria 权重之和必须大于 0".to_string());
                    }
                }
            }
        }
    }

    stats.insert("parameters".into(), json!(parameters.len()));
    stats.insert("outputs".into(), json!(outputs.len()));

    // Real deterministic solver validation for kinematics experiments.
    if motion_system == "kinematics" && kinematics_structure_ok {
        match solve_kinematics_full_cycle(manifest_ref, angle_step) {
            Ok(solver_stats) => {
                if let Some(obj) = solver_stats.as_object() {
                    for (k, v) in obj {
                        stats.insert(k.clone(), v.clone());
                    }
                }
                stats.insert("solver".into(), solver_stats);
            }
            Err(message) => errors.push(message),
        }
    }

    ValidationReport {
        valid: errors.is_empty(),
        errors,
        warnings,
        stats: Value::Object(stats),
    }
}

// ---------------------------------------------------------------------------
// Deterministic planar constraint solver (mirrors web/src/three/kinematics.ts)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
struct KBody {
    id: String,
    ground: bool,
}

#[derive(Debug, Clone, Copy)]
struct KPoint {
    body: usize,
    x: f64,
    y: f64,
}

#[derive(Debug, Clone)]
enum KConstraint {
    Revolute {
        a: usize,
        b: usize,
    },
    Prismatic {
        point: usize,
        through: (f64, f64),
        axis: (f64, f64),
    },
    Distance {
        a: usize,
        b: usize,
        length: f64,
    },
    Gear {
        a: usize,
        b: usize,
        teeth_a: f64,
        teeth_b: f64,
        internal: bool,
    },
    Belt {
        a: usize,
        b: usize,
        radius_a: f64,
        radius_b: f64,
    },
    Screw {
        body: usize,
        point: usize,
        axis: (f64, f64),
        lead: f64,
    },
    Cam {
        follower_body: usize,
        follower_point: usize,
        driver: usize,
        theta: Vec<f64>,
        lift: Vec<f64>,
        dir: (f64, f64),
    },
    Fixed {
        body: usize,
    },
}

#[derive(Debug, Clone)]
struct KDriver {
    body: usize,
    rpm: f64,
}

#[derive(Debug, Clone)]
struct KSpec {
    bodies: Vec<KBody>,
    points: Vec<KPoint>,
    constraints: Vec<KConstraint>,
    drivers: Vec<KDriver>,
    body_var: Vec<Option<usize>>,
    unknowns: usize,
    equations: usize,
}

fn point_ref(
    ref_value: &str,
    body_ids: &HashMap<String, usize>,
    point_map: &HashMap<String, usize>,
) -> Result<usize, String> {
    let Some((body_id, _name)) = ref_value.split_once('.') else {
        return Err(format!("点引用「{ref_value}」格式应为 构件.点"));
    };
    if !body_ids.contains_key(body_id) {
        return Err(format!("引用了不存在的构件「{body_id}」"));
    }
    point_map
        .get(ref_value)
        .copied()
        .ok_or_else(|| format!("引用了不存在的点「{ref_value}」"))
}

fn parse_xy(value: &Value, label: &str) -> Result<(f64, f64), String> {
    let arr = value
        .as_array()
        .ok_or_else(|| format!("{label} 必须是 [x,y] 或 [x,y,z]"))?;
    if arr.len() < 2 || arr.len() > 3 {
        return Err(format!("{label} 必须是 [x,y] 或 [x,y,z]"));
    }
    let x = arr[0].as_f64().filter(|v| v.is_finite());
    let y = arr[1].as_f64().filter(|v| v.is_finite());
    match (x, y) {
        (Some(x), Some(y)) => Ok((x, y)),
        _ => Err(format!("{label} 坐标必须是有限数字")),
    }
}

fn normalize_axis(axis: (f64, f64), label: &str) -> Result<(f64, f64), String> {
    let len = (axis.0 * axis.0 + axis.1 * axis.1).sqrt();
    if len < 1e-12 {
        return Err(format!("{label} 平面方向退化"));
    }
    Ok((axis.0 / len, axis.1 / len))
}

fn parse_kinematics_spec(manifest: &Value) -> Result<(KSpec, Option<(bool, bool)>), String> {
    let spec = manifest
        .get("kinematics")
        .and_then(|v| v.as_object())
        .ok_or_else(|| "运动学实验要求 manifest 含 kinematics 约束图".to_string())?;
    let bodies_raw = spec
        .get("bodies")
        .and_then(|v| v.as_array())
        .ok_or_else(|| "kinematics.bodies 不能为空".to_string())?;
    let mut bodies = Vec::new();
    let mut body_ids: HashMap<String, usize> = HashMap::new();
    let mut ground: Vec<bool> = Vec::new();
    for (index, body) in bodies_raw.iter().enumerate() {
        let obj = body
            .as_object()
            .ok_or_else(|| format!("kinematics.bodies[{index}] 必须是对象"))?;
        let id = obj
            .get("id")
            .and_then(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .ok_or_else(|| format!("kinematics.bodies[{index}].id 无效"))?
            .to_string();
        let is_ground = obj.get("ground").and_then(|v| v.as_bool()).unwrap_or(false);
        body_ids.insert(id.clone(), bodies.len());
        bodies.push(KBody {
            id,
            ground: is_ground,
        });
        ground.push(is_ground);
    }
    let mut points: Vec<KPoint> = Vec::new();
    let mut point_map: HashMap<String, usize> = HashMap::new();
    let mut body_points: Vec<Vec<usize>> = vec![Vec::new(); bodies.len()];
    let points_obj = spec
        .get("points")
        .and_then(|v| v.as_object())
        .ok_or_else(|| "kinematics.points 必须是对象".to_string())?;
    for (body_id, point_map_val) in points_obj {
        let Some(&body_idx) = body_ids.get(body_id) else {
            return Err(format!("kinematics.points 引用了不存在的构件「{body_id}」"));
        };
        let Some(pm) = point_map_val.as_object() else {
            return Err(format!("kinematics.points.{body_id} 必须是对象"));
        };
        for (name, coord) in pm {
            let (x, y) = parse_xy(coord, &format!("运动学点 {body_id}.{name}"))?;
            let idx = points.len();
            points.push(KPoint {
                body: body_idx,
                x,
                y,
            });
            point_map.insert(format!("{body_id}.{name}"), idx);
            body_points[body_idx].push(idx);
        }
    }
    // Representative point per body: unique point if present, else body origin.
    let mut rep_point: Vec<usize> = vec![0; bodies.len()];
    for body_idx in 0..bodies.len() {
        if body_points[body_idx].len() == 1 {
            rep_point[body_idx] = body_points[body_idx][0];
        } else {
            let idx = points.len();
            points.push(KPoint {
                body: body_idx,
                x: 0.0,
                y: 0.0,
            });
            rep_point[body_idx] = idx;
        }
    }
    let constraints_raw = spec
        .get("constraints")
        .and_then(|v| v.as_array())
        .ok_or_else(|| "kinematics.constraints 必须是数组".to_string())?;
    let mut fixed_body: Vec<bool> = ground.clone();
    for c in constraints_raw {
        if let Some(obj) = c.as_object() {
            if obj.get("type").and_then(|v| v.as_str()) == Some("fixed") {
                if let Some(body) = obj.get("body").and_then(|v| v.as_str()) {
                    if let Some(&idx) = body_ids.get(body) {
                        fixed_body[idx] = true;
                    }
                }
            }
        }
    }
    let mut constraints: Vec<KConstraint> = Vec::new();
    let mut revolute_edges: Vec<(usize, usize, usize, usize)> = Vec::new(); // body_a, point_a, body_b, point_b
    for (index, c) in constraints_raw.iter().enumerate() {
        let obj = c
            .as_object()
            .ok_or_else(|| format!("约束[{index}] 必须是对象"))?;
        let ctype = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
        if !SUPPORTED_CONSTRAINTS.contains(&ctype) {
            return Err(format!("约束[{index}] 类型「{ctype}」不被现有求解器支持"));
        }
        match ctype {
            "revolute" => {
                let a_ref = obj.get("a").and_then(|v| v.as_str()).unwrap_or("");
                let b_ref = obj.get("b").and_then(|v| v.as_str()).unwrap_or("");
                let a = point_ref(a_ref, &body_ids, &point_map)?;
                let b = point_ref(b_ref, &body_ids, &point_map)?;
                if points[a].body == points[b].body
                    && (points[a].x - points[b].x).abs() < 1e-12
                    && (points[a].y - points[b].y).abs() < 1e-12
                    && a == b
                {
                    return Err(format!(
                        "revolute 的两个端点相同（{a_ref}），这不是有效约束"
                    ));
                }
                if a == b {
                    return Err(format!(
                        "revolute 的两个端点相同（{a_ref}），这不是有效约束"
                    ));
                }
                revolute_edges.push((points[a].body, a, points[b].body, b));
                constraints.push(KConstraint::Revolute { a, b });
            }
            "prismatic" => {
                let body_id = obj.get("body").and_then(|v| v.as_str()).unwrap_or("");
                let Some(&body) = body_ids.get(body_id) else {
                    return Err(format!(
                        "约束[{index}].body 引用了不存在的构件「{body_id}」"
                    ));
                };
                let point = match obj.get("point").and_then(|v| v.as_str()) {
                    Some(name) if !name.is_empty() => {
                        point_ref(&format!("{body_id}.{name}"), &body_ids, &point_map)?
                    }
                    _ => rep_point[body],
                };
                let line = obj
                    .get("line")
                    .and_then(|v| v.as_object())
                    .ok_or_else(|| format!("约束[{index}].line 缺失"))?;
                let through = parse_xy(
                    line.get("through").unwrap_or(&Value::Null),
                    &format!("约束[{index}].line.through"),
                )?;
                let axis_raw = parse_xy(
                    line.get("axis").unwrap_or(&Value::Null),
                    &format!("约束[{index}].line.axis"),
                )?;
                let axis = normalize_axis(axis_raw, &format!("约束[{index}] 导路方向"))?;
                constraints.push(KConstraint::Prismatic {
                    point,
                    through,
                    axis,
                });
            }
            "distance" => {
                let a_ref = obj.get("a").and_then(|v| v.as_str()).unwrap_or("");
                let b_ref = obj.get("b").and_then(|v| v.as_str()).unwrap_or("");
                let a = point_ref(a_ref, &body_ids, &point_map)?;
                let b = point_ref(b_ref, &body_ids, &point_map)?;
                let length = match obj.get("length") {
                    None | Some(Value::Null) => {
                        let dx = points[a].x - points[b].x;
                        let dy = points[a].y - points[b].y;
                        (dx * dx + dy * dy).sqrt()
                    }
                    Some(v) => v
                        .as_f64()
                        .filter(|n| n.is_finite() && *n > 0.0)
                        .ok_or_else(|| format!("约束[{index}] distance 的长度必须是正数"))?,
                };
                if length <= 0.0 || !length.is_finite() {
                    return Err(format!("约束[{index}] distance 的长度必须是正数"));
                }
                constraints.push(KConstraint::Distance { a, b, length });
            }
            "gear" => {
                let a_id = obj.get("a").and_then(|v| v.as_str()).unwrap_or("");
                let b_id = obj.get("b").and_then(|v| v.as_str()).unwrap_or("");
                let Some(&a) = body_ids.get(a_id) else {
                    return Err(format!("约束[{index}].a 引用了不存在的构件"));
                };
                let Some(&b) = body_ids.get(b_id) else {
                    return Err(format!("约束[{index}].b 引用了不存在的构件"));
                };
                if a == b {
                    return Err("gear 的两个构件不能相同".to_string());
                }
                let teeth_a = obj
                    .get("teethA")
                    .and_then(|v| v.as_f64())
                    .filter(|n| n.is_finite() && *n > 0.0)
                    .ok_or_else(|| "gear.teethA / teethB 必须是正数".to_string())?;
                let teeth_b = obj
                    .get("teethB")
                    .and_then(|v| v.as_f64())
                    .filter(|n| n.is_finite() && *n > 0.0)
                    .ok_or_else(|| "gear.teethA / teethB 必须是正数".to_string())?;
                let internal = obj
                    .get("internal")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false);
                constraints.push(KConstraint::Gear {
                    a,
                    b,
                    teeth_a,
                    teeth_b,
                    internal,
                });
            }
            "belt" => {
                let a_id = obj.get("a").and_then(|v| v.as_str()).unwrap_or("");
                let b_id = obj.get("b").and_then(|v| v.as_str()).unwrap_or("");
                let Some(&a) = body_ids.get(a_id) else {
                    return Err(format!("约束[{index}].a 引用了不存在的构件"));
                };
                let Some(&b) = body_ids.get(b_id) else {
                    return Err(format!("约束[{index}].b 引用了不存在的构件"));
                };
                if a == b {
                    return Err("belt 的两个构件不能相同".to_string());
                }
                let radius_a = obj
                    .get("radiusA")
                    .and_then(|v| v.as_f64())
                    .filter(|n| n.is_finite() && *n > 0.0)
                    .ok_or_else(|| "belt.radiusA / radiusB 必须是正数".to_string())?;
                let radius_b = obj
                    .get("radiusB")
                    .and_then(|v| v.as_f64())
                    .filter(|n| n.is_finite() && *n > 0.0)
                    .ok_or_else(|| "belt.radiusA / radiusB 必须是正数".to_string())?;
                constraints.push(KConstraint::Belt {
                    a,
                    b,
                    radius_a,
                    radius_b,
                });
            }
            "screw" => {
                let body_id = obj.get("body").and_then(|v| v.as_str()).unwrap_or("");
                let Some(&body) = body_ids.get(body_id) else {
                    return Err(format!("约束[{index}].body 引用了不存在的构件"));
                };
                let lead = obj
                    .get("lead")
                    .and_then(|v| v.as_f64())
                    .filter(|n| n.is_finite() && *n != 0.0)
                    .ok_or_else(|| "screw.lead 必须是非零有限数（mm/转）".to_string())?;
                let axis_raw = parse_xy(
                    obj.get("axis").unwrap_or(&Value::Null),
                    &format!("kinematics.screw.{body_id}.axis"),
                )?;
                let axis = normalize_axis(axis_raw, &format!("kinematics.screw.{body_id}.axis"))?;
                constraints.push(KConstraint::Screw {
                    body,
                    point: rep_point[body],
                    axis,
                    lead,
                });
            }
            "cam" => {
                let follower_id = obj.get("follower").and_then(|v| v.as_str()).unwrap_or("");
                let driver_id = obj.get("driver").and_then(|v| v.as_str()).unwrap_or("");
                let Some(&follower) = body_ids.get(follower_id) else {
                    return Err(format!("约束[{index}].follower 引用了不存在的构件"));
                };
                let Some(&driver) = body_ids.get(driver_id) else {
                    return Err(format!("约束[{index}].driver 引用了不存在的构件"));
                };
                if follower == driver {
                    return Err("cam 的 driver 与 follower 不能是同一构件".to_string());
                }
                let profile = obj
                    .get("profile")
                    .and_then(|v| v.as_object())
                    .ok_or_else(|| {
                        "cam.profile.theta / lift 必须是等长数组且至少 2 项".to_string()
                    })?;
                let theta: Vec<f64> = profile
                    .get("theta")
                    .and_then(|v| v.as_array())
                    .map(|arr| arr.iter().filter_map(|v| v.as_f64()).collect())
                    .unwrap_or_default();
                let lift: Vec<f64> = profile
                    .get("lift")
                    .and_then(|v| v.as_array())
                    .map(|arr| arr.iter().filter_map(|v| v.as_f64()).collect())
                    .unwrap_or_default();
                if theta.len() != lift.len() || theta.len() < 2 {
                    return Err("cam.profile.theta / lift 必须是等长数组且至少 2 项".to_string());
                }
                for i in 1..theta.len() {
                    if theta[i] <= theta[i - 1] {
                        return Err("cam.profile.theta 必须严格递增（单位：度）".to_string());
                    }
                }
                constraints.push(KConstraint::Cam {
                    follower_body: follower,
                    follower_point: rep_point[follower],
                    driver,
                    theta,
                    lift,
                    dir: (0.0, 0.0),
                });
            }
            "fixed" => {
                let body_id = obj.get("body").and_then(|v| v.as_str()).unwrap_or("");
                let Some(&body) = body_ids.get(body_id) else {
                    return Err(format!("约束[{index}].body 引用了不存在的构件"));
                };
                constraints.push(KConstraint::Fixed { body });
            }
            _ => unreachable!(),
        }
    }
    // Resolve cam follower directions from prismatic guides (default +Y).
    let mut prismatic_axes: HashMap<usize, (f64, f64)> = HashMap::new();
    for c in &constraints {
        if let KConstraint::Prismatic { point, axis, .. } = c {
            let body = points[*point].body;
            prismatic_axes.entry(body).or_insert(*axis);
        }
    }
    for c in constraints.iter_mut() {
        if let KConstraint::Cam {
            follower_body, dir, ..
        } = c
        {
            *dir = *prismatic_axes.get(follower_body).unwrap_or(&(0.0, 1.0));
        }
    }
    let drivers_raw = spec
        .get("drivers")
        .and_then(|v| v.as_array())
        .ok_or_else(|| "kinematics.drivers 必须是数组".to_string())?;
    if drivers_raw.len() != 1 {
        return Err("kinematics.drivers 必须且只能有一个驱动（多驱动/差动暂不支持）".to_string());
    }
    let driver_obj = drivers_raw[0]
        .as_object()
        .ok_or_else(|| "kinematics.drivers[0] 必须是对象".to_string())?;
    if driver_obj.get("type").and_then(|v| v.as_str()) != Some("angle") {
        return Err("运动学实验仅支持 angle 角度驱动".to_string());
    }
    let driver_body_id = driver_obj
        .get("body")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    let Some(&driver_body) = body_ids.get(driver_body_id) else {
        return Err(format!("驱动引用了不存在的构件「{driver_body_id}」"));
    };
    let rpm = driver_obj
        .get("rpm")
        .and_then(|v| v.as_f64())
        .filter(|n| n.is_finite() && *n > 0.0)
        .ok_or_else(|| "角度驱动 rpm 必须为正数".to_string())?;
    let drivers = vec![KDriver {
        body: driver_body,
        rpm,
    }];

    let mut body_var: Vec<Option<usize>> = vec![None; bodies.len()];
    let mut next_var = 0usize;
    for body_idx in 0..bodies.len() {
        if !fixed_body[body_idx] {
            body_var[body_idx] = Some(next_var);
            next_var += 3;
        }
    }
    let mut equations = drivers.len();
    for c in &constraints {
        equations += match c {
            KConstraint::Revolute { .. } | KConstraint::Prismatic { .. } => 2,
            KConstraint::Distance { .. }
            | KConstraint::Gear { .. }
            | KConstraint::Belt { .. }
            | KConstraint::Screw { .. }
            | KConstraint::Cam { .. } => 1,
            KConstraint::Fixed { .. } => 0,
        };
    }
    let unknowns = next_var;

    // Four-bar Grashof check (4 bodies / 4 revolute joints closed loop).
    let fourbar = detect_fourbar_grashof(&bodies, &points, &revolute_edges);

    let mut spec_out = KSpec {
        bodies,
        points,
        constraints,
        drivers,
        body_var,
        unknowns,
        equations,
    };
    normalize_kinematics_scale(&mut spec_out);
    Ok((spec_out, fourbar))
}

fn detect_fourbar_grashof(
    _bodies: &[KBody],
    points: &[KPoint],
    revolute_edges: &[(usize, usize, usize, usize)],
) -> Option<(bool, bool)> {
    if revolute_edges.len() != 4 {
        return None;
    }
    let mut body_set: HashSet<usize> = HashSet::new();
    let mut degree: HashMap<usize, usize> = HashMap::new();
    let mut joints: HashMap<usize, Vec<usize>> = HashMap::new();
    for &(body_a, point_a, body_b, point_b) in revolute_edges {
        if body_a == body_b {
            return None;
        }
        body_set.insert(body_a);
        body_set.insert(body_b);
        *degree.entry(body_a).or_insert(0) += 1;
        *degree.entry(body_b).or_insert(0) += 1;
        joints.entry(body_a).or_default().push(point_a);
        joints.entry(body_b).or_default().push(point_b);
    }
    if body_set.len() != 4 || degree.values().any(|d| *d != 2) {
        return None;
    }
    let mut lengths: Vec<f64> = Vec::new();
    for body in body_set {
        let list = joints.get(&body)?;
        let unique: HashSet<usize> = list.iter().copied().collect();
        if unique.len() != 2 {
            return None;
        }
        let p1 = points[list[0]];
        let p2 = points[list[1]];
        let len = ((p1.x - p2.x).powi(2) + (p1.y - p2.y).powi(2)).sqrt();
        if !len.is_finite() || len <= 1e-9 {
            return None;
        }
        lengths.push(len);
    }
    lengths.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let shortest = lengths[0];
    let longest = lengths[3];
    let others = lengths[1] + lengths[2];
    let grashof = shortest + longest <= others + 1e-6 * (shortest + longest + others);
    Some((true, grashof))
}

fn normalize_kinematics_scale(spec: &mut KSpec) {
    let mut max_abs = 0.0f64;
    let update = |max: &mut f64, value: f64| {
        if value.is_finite() {
            let a = value.abs();
            if a > *max {
                *max = a;
            }
        }
    };
    for p in &spec.points {
        update(&mut max_abs, p.x);
        update(&mut max_abs, p.y);
    }
    for c in &spec.constraints {
        match c {
            KConstraint::Prismatic { through, .. } => {
                update(&mut max_abs, through.0);
                update(&mut max_abs, through.1);
            }
            KConstraint::Distance { length, .. } => update(&mut max_abs, *length),
            KConstraint::Screw { lead, .. } => update(&mut max_abs, *lead),
            KConstraint::Cam { lift, .. } => {
                for v in lift {
                    update(&mut max_abs, *v);
                }
            }
            _ => {}
        }
    }
    let scale = if max_abs > 1.0 { max_abs } else { 1.0 };
    if scale == 1.0 {
        return;
    }
    for p in spec.points.iter_mut() {
        p.x /= scale;
        p.y /= scale;
    }
    for c in spec.constraints.iter_mut() {
        match c {
            KConstraint::Prismatic { through, .. } => {
                through.0 /= scale;
                through.1 /= scale;
            }
            KConstraint::Distance { length, .. } => *length /= scale,
            KConstraint::Screw { lead, .. } => *lead /= scale,
            KConstraint::Cam { lift, .. } => {
                for v in lift.iter_mut() {
                    *v /= scale;
                }
            }
            _ => {}
        }
    }
}

fn cam_lift(theta_table: &[f64], lift: &[f64], angle_rad: f64) -> (f64, f64) {
    let angle = ((angle_rad.to_degrees() % 360.0) + 360.0) % 360.0;
    if angle <= theta_table[0] {
        let span = theta_table[1] - theta_table[0];
        let slope = if span > 0.0 {
            ((lift[1] - lift[0]) / span) * 180.0 / std::f64::consts::PI
        } else {
            0.0
        };
        return (lift[0], slope);
    }
    let last = theta_table.len() - 1;
    if angle >= theta_table[last] {
        return (lift[last], 0.0);
    }
    let mut lo = 0usize;
    let mut hi = last;
    while hi - lo > 1 {
        let mid = (lo + hi) / 2;
        if theta_table[mid] <= angle {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    let span = theta_table[hi] - theta_table[lo];
    let t = if span > 0.0 {
        (angle - theta_table[lo]) / span
    } else {
        0.0
    };
    let value = lift[lo] + (lift[hi] - lift[lo]) * t;
    let slope_per_deg = if span > 0.0 {
        (lift[hi] - lift[lo]) / span
    } else {
        0.0
    };
    (value, slope_per_deg * 180.0 / std::f64::consts::PI)
}

fn max_abs(values: &[f64]) -> f64 {
    values.iter().fold(0.0f64, |acc, v| acc.max(v.abs()))
}

fn solve_linear(mut a: Vec<Vec<f64>>, mut b: Vec<f64>) -> Option<Vec<f64>> {
    let n = b.len();
    if n == 0 {
        return Some(Vec::new());
    }
    for col in 0..n {
        let mut pivot = col;
        let mut best = a[col][col].abs();
        for row in (col + 1)..n {
            let v = a[row][col].abs();
            if v > best {
                best = v;
                pivot = row;
            }
        }
        if best < 1e-30 {
            return None;
        }
        if pivot != col {
            a.swap(pivot, col);
            b.swap(pivot, col);
        }
        let diag = a[col][col];
        for row in (col + 1)..n {
            let factor = a[row][col] / diag;
            if factor == 0.0 {
                continue;
            }
            for k in col..n {
                a[row][k] -= factor * a[col][k];
            }
            b[row] -= factor * b[col];
        }
    }
    let mut x = vec![0.0f64; n];
    for row in (0..n).rev() {
        let mut sum = b[row];
        for col in (row + 1)..n {
            sum -= a[row][col] * x[col];
        }
        x[row] = sum / a[row][row];
    }
    Some(x)
}

struct EvalContext<'a> {
    spec: &'a KSpec,
    dx: Vec<f64>,
    dy: Vec<f64>,
    cos: Vec<f64>,
    sin: Vec<f64>,
    theta: Vec<f64>,
}

impl<'a> EvalContext<'a> {
    fn new(spec: &'a KSpec, q: &[f64]) -> Self {
        let n = spec.bodies.len();
        let mut dx = vec![0.0; n];
        let mut dy = vec![0.0; n];
        let mut cos = vec![1.0; n];
        let mut sin = vec![0.0; n];
        let mut theta = vec![0.0; n];
        for body in 0..n {
            if let Some(idx) = spec.body_var[body] {
                dx[body] = q[idx];
                dy[body] = q[idx + 1];
                theta[body] = q[idx + 2];
                cos[body] = theta[body].cos();
                sin[body] = theta[body].sin();
            }
        }
        Self {
            spec,
            dx,
            dy,
            cos,
            sin,
            theta,
        }
    }

    fn point_at(&self, point_idx: usize) -> (f64, f64) {
        let p = self.spec.points[point_idx];
        if self.spec.body_var[p.body].is_some() {
            let c = self.cos[p.body];
            let s = self.sin[p.body];
            (
                self.dx[p.body] + c * p.x - s * p.y,
                self.dy[p.body] + s * p.x + c * p.y,
            )
        } else {
            (p.x, p.y)
        }
    }

    fn add_point_deriv(&self, row: &mut [f64], point_idx: usize, sx: f64, sy: f64) {
        let p = self.spec.points[point_idx];
        let Some(idx) = self.spec.body_var[p.body] else {
            return;
        };
        let c = self.cos[p.body];
        let s = self.sin[p.body];
        row[idx] += sx;
        row[idx + 1] += sy;
        row[idx + 2] += sx * (-s * p.x - c * p.y) + sy * (c * p.x - s * p.y);
    }

    fn add_theta_deriv(&self, row: &mut [f64], body: usize, value: f64) {
        if let Some(idx) = self.spec.body_var[body] {
            row[idx + 2] += value;
        }
    }
}

fn eval_system(
    spec: &KSpec,
    q: &[f64],
    target_angle: f64,
    want_jac: bool,
) -> (Vec<f64>, Vec<Vec<f64>>) {
    let ctx = EvalContext::new(spec, q);
    let n = spec.unknowns;
    let mut residuals: Vec<f64> = Vec::with_capacity(spec.equations);
    let mut jac: Vec<Vec<f64>> = Vec::new();
    let new_row = || {
        if want_jac {
            vec![0.0f64; n]
        } else {
            Vec::new()
        }
    };
    for c in &spec.constraints {
        match c {
            KConstraint::Revolute { a, b } => {
                let (ax, ay) = ctx.point_at(*a);
                let (bx, by) = ctx.point_at(*b);
                residuals.push(ax - bx);
                if want_jac {
                    let mut row = new_row();
                    ctx.add_point_deriv(&mut row, *a, 1.0, 0.0);
                    ctx.add_point_deriv(&mut row, *b, -1.0, 0.0);
                    jac.push(row);
                }
                residuals.push(ay - by);
                if want_jac {
                    let mut row = new_row();
                    ctx.add_point_deriv(&mut row, *a, 0.0, 1.0);
                    ctx.add_point_deriv(&mut row, *b, 0.0, -1.0);
                    jac.push(row);
                }
            }
            KConstraint::Prismatic {
                point,
                through,
                axis,
            } => {
                let (px, py) = ctx.point_at(*point);
                let dx = px - through.0;
                let dy = py - through.1;
                residuals.push(dx * axis.1 - dy * axis.0);
                if want_jac {
                    let mut row = new_row();
                    ctx.add_point_deriv(&mut row, *point, axis.1, -axis.0);
                    jac.push(row);
                }
                residuals.push(ctx.theta[spec.points[*point].body]);
                if want_jac {
                    let mut row = new_row();
                    ctx.add_theta_deriv(&mut row, spec.points[*point].body, 1.0);
                    jac.push(row);
                }
            }
            KConstraint::Distance { a, b, length } => {
                let (ax, ay) = ctx.point_at(*a);
                let (bx, by) = ctx.point_at(*b);
                let dx = ax - bx;
                let dy = ay - by;
                residuals.push(dx * dx + dy * dy - length * length);
                if want_jac {
                    let mut row = new_row();
                    ctx.add_point_deriv(&mut row, *a, 2.0 * dx, 2.0 * dy);
                    ctx.add_point_deriv(&mut row, *b, -2.0 * dx, -2.0 * dy);
                    jac.push(row);
                }
            }
            KConstraint::Gear {
                a,
                b,
                teeth_a,
                teeth_b,
                internal,
            } => {
                let slope_b = if *internal { -*teeth_b } else { *teeth_b };
                residuals.push(teeth_a * ctx.theta[*a] + slope_b * ctx.theta[*b]);
                if want_jac {
                    let mut row = new_row();
                    ctx.add_theta_deriv(&mut row, *a, *teeth_a);
                    ctx.add_theta_deriv(&mut row, *b, slope_b);
                    jac.push(row);
                }
            }
            KConstraint::Belt {
                a,
                b,
                radius_a,
                radius_b,
            } => {
                residuals.push(radius_a * ctx.theta[*a] - radius_b * ctx.theta[*b]);
                if want_jac {
                    let mut row = new_row();
                    ctx.add_theta_deriv(&mut row, *a, *radius_a);
                    ctx.add_theta_deriv(&mut row, *b, -*radius_b);
                    jac.push(row);
                }
            }
            KConstraint::Screw {
                point, axis, lead, ..
            } => {
                let (px, py) = ctx.point_at(*point);
                let p = spec.points[*point];
                let dx = px - p.x;
                let dy = py - p.y;
                let theta_body = ctx.theta[p.body];
                residuals.push(
                    dx * axis.0 + dy * axis.1 - (*lead * theta_body) / (2.0 * std::f64::consts::PI),
                );
                if want_jac {
                    let mut row = new_row();
                    ctx.add_point_deriv(&mut row, *point, axis.0, axis.1);
                    ctx.add_theta_deriv(&mut row, p.body, -(*lead) / (2.0 * std::f64::consts::PI));
                    jac.push(row);
                }
            }
            KConstraint::Cam {
                follower_point,
                driver,
                theta,
                lift,
                dir,
                ..
            } => {
                let driver_angle = ctx.theta[*driver];
                let (value, slope) = cam_lift(theta, lift, driver_angle);
                let (px, py) = ctx.point_at(*follower_point);
                let home = spec.points[*follower_point];
                let dx = px - home.x;
                let dy = py - home.y;
                residuals.push(value - (dx * dir.0 + dy * dir.1));
                if want_jac {
                    let mut row = new_row();
                    ctx.add_point_deriv(&mut row, *follower_point, -dir.0, -dir.1);
                    ctx.add_theta_deriv(&mut row, *driver, slope);
                    jac.push(row);
                }
            }
            KConstraint::Fixed { .. } => {}
        }
    }
    for driver in &spec.drivers {
        residuals.push(ctx.theta[driver.body] - target_angle);
        if want_jac {
            let mut row = new_row();
            ctx.add_theta_deriv(&mut row, driver.body, 1.0);
            jac.push(row);
        }
    }
    (residuals, jac)
}

const SOLVE_TOL: f64 = 1e-12;
const ACCEPT_TOL: f64 = 1e-7;

fn solve_angle(
    spec: &KSpec,
    q_start: &[f64],
    target_angle: f64,
) -> Result<(Vec<f64>, f64), String> {
    let n = spec.unknowns;
    if n == 0 {
        return Err("机构没有可动构件".to_string());
    }
    let mut q = q_start.to_vec();
    let (mut f, _) = eval_system(spec, &q, target_angle, false);
    let mut lambda = 1e-6f64;
    for _iter in 0..60 {
        let norm = max_abs(&f);
        if !norm.is_finite() {
            return Err("约束求解出现非有限值".to_string());
        }
        if norm < SOLVE_TOL {
            return Ok((q, norm));
        }
        let (_, jac) = eval_system(spec, &q, target_angle, true);
        let m = f.len();
        let cost0: f64 = 0.5 * f.iter().map(|v| v * v).sum::<f64>();
        let mut accepted = false;
        let mut last_dq = f64::INFINITY;
        for _attempt in 0..10 {
            let mut a = vec![vec![0.0f64; n]; n];
            let mut g = vec![0.0f64; n];
            for r in 0..m {
                let row = &jac[r];
                let fr = f[r];
                for i in 0..n {
                    let ji = row[i];
                    if ji == 0.0 {
                        continue;
                    }
                    g[i] += ji * fr;
                    for j in 0..n {
                        a[i][j] += ji * row[j];
                    }
                }
            }
            for i in 0..n {
                a[i][i] += lambda * a[i][i].max(1e-9);
            }
            let rhs: Vec<f64> = g.iter().map(|v| -v).collect();
            let Some(dq) = solve_linear(a, rhs) else {
                lambda = (lambda * 10.0).min(1e-2);
                continue;
            };
            let qn: Vec<f64> = q.iter().zip(dq.iter()).map(|(a, b)| a + b).collect();
            let (fn_res, _) = eval_system(spec, &qn, target_angle, false);
            let costn: f64 = 0.5 * fn_res.iter().map(|v| v * v).sum::<f64>();
            if costn < cost0 {
                q = qn;
                f = fn_res;
                last_dq = max_abs(&dq);
                lambda = (lambda / 3.0).max(1e-12);
                accepted = true;
                break;
            }
            lambda = (lambda * 10.0).min(1e-2);
        }
        if !accepted {
            return Err(format!("残差 ‖F‖∞ = {:.3e}", max_abs(&f)));
        }
        if last_dq < 1e-14 {
            let residual = max_abs(&f);
            if residual > ACCEPT_TOL {
                return Err(format!("残差 ‖F‖∞ = {residual:.3e}"));
            }
            return Ok((q, residual));
        }
    }
    let residual = max_abs(&f);
    if residual > ACCEPT_TOL {
        return Err(format!("残差 ‖F‖∞ = {residual:.3e}"));
    }
    Ok((q, residual))
}

fn march_angle(
    spec: &KSpec,
    q_start: &[f64],
    from_angle: f64,
    to_angle: f64,
    depth: usize,
) -> Result<Vec<f64>, String> {
    let mid = (from_angle + to_angle) / 2.0;
    let q_mid = match solve_angle(spec, q_start, mid) {
        Ok((q, _)) => q,
        Err(err) => {
            if depth >= 6 {
                return Err(err);
            }
            march_angle(spec, q_start, from_angle, mid, depth + 1)?
        }
    };
    match solve_angle(spec, &q_mid, to_angle) {
        Ok((q, _)) => Ok(q),
        Err(err) => {
            if depth >= 6 {
                return Err(err);
            }
            march_angle(spec, &q_mid, mid, to_angle, depth + 1)
        }
    }
}

fn solve_kinematics_full_cycle(manifest: &Value, angle_step: f64) -> Result<Value, String> {
    let (spec, fourbar) = parse_kinematics_spec(manifest)?;
    let dof = spec.unknowns as i64 - spec.equations as i64;
    if let Some((is_fourbar, grashof)) = fourbar {
        if is_fourbar && !grashof {
            return Err(
                "四杆机构不满足 Grashof 条件（最短杆与最长杆之和大于其余两杆之和），主动件无法整周转动"
                    .to_string(),
            );
        }
    }
    let segments = (360.0 / angle_step).round().max(1.0) as i64;
    let mut q = vec![0.0f64; spec.unknowns];
    let mut max_residual = 0.0f64;
    let mut prev_angle = 0.0f64;
    for i in 0..=segments {
        let angle_deg = 360.0 * (i as f64) / (segments as f64);
        let target = angle_deg.to_radians();
        match solve_angle(&spec, &q, target) {
            Ok((qn, residual)) => {
                q = qn;
                max_residual = max_residual.max(residual);
            }
            Err(err) => match march_angle(&spec, &q, prev_angle, target, 0) {
                Ok(qn) => {
                    q = qn;
                }
                Err(_) => {
                    return Err(format!(
                        "完整周期运动学求解失败（驱动角 {angle_deg:.1}° 处约束求解未收敛：{err}）"
                    ));
                }
            },
        }
        prev_angle = target;
    }
    Ok(json!({
        "dof": dof,
        "unknowns": spec.unknowns,
        "equations": spec.equations,
        "angles_sampled": segments + 1,
        "fourbar": fourbar.map(|(is_fourbar, _)| is_fourbar).unwrap_or(false),
        "grashof": fourbar.map(|(_, grashof)| grashof).unwrap_or(false),
        "max_residual": max_residual,
    }))
}
