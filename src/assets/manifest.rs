use std::collections::{BTreeMap, HashSet};

use serde_json::{json, Map, Value};

fn is_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|v| v != 0.0).unwrap_or(false),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(m) => !m.is_empty(),
    }
}

/// Canonical manifest node names. Only `nodes` object maps are canonical; the
/// array fallback is kept purely for tolerant reads of historical rows.
pub fn manifest_node_names(manifest: &Value) -> Vec<String> {
    let Some(nodes) = manifest.get("nodes") else {
        return Vec::new();
    };
    if let Some(map) = nodes.as_object() {
        return map.keys().filter(|key| !key.is_empty()).cloned().collect();
    }
    if let Some(items) = nodes.as_array() {
        return items
            .iter()
            .filter_map(|item| item.as_str())
            .filter(|name| !name.is_empty())
            .map(|name| name.to_string())
            .collect();
    }
    Vec::new()
}

pub fn manifest_node_labels(manifest: &Value) -> BTreeMap<String, String> {
    let mut labels = BTreeMap::new();
    let Some(nodes) = manifest.get("nodes") else {
        return labels;
    };
    if let Some(map) = nodes.as_object() {
        for (name, info) in map {
            if name.is_empty() {
                continue;
            }
            let label = info
                .as_object()
                .and_then(|obj| obj.get("label"))
                .and_then(|v| v.as_str())
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| name.clone());
            labels.insert(name.clone(), label);
        }
    } else if let Some(items) = nodes.as_array() {
        for item in items {
            if let Some(name) = item.as_str() {
                if !name.is_empty() {
                    labels.insert(name.to_string(), name.to_string());
                }
            }
        }
    }
    labels
}

pub fn manifest_capabilities(manifest: &Value) -> Value {
    let has_nodes = !manifest_node_names(manifest).is_empty();
    let explode = manifest.get("explode").map(is_truthy).unwrap_or(false);
    let assembly = manifest
        .get("assembly_steps")
        .and_then(|v| v.as_array())
        .map(|arr| !arr.is_empty())
        .unwrap_or(false);
    let motion = manifest
        .get("motions")
        .and_then(|v| v.as_array())
        .map(|arr| !arr.is_empty())
        .unwrap_or(false)
        || manifest.get("kinematics").map(is_truthy).unwrap_or(false);
    json!({
        "structure": has_nodes,
        "explode": explode,
        "assembly": assembly,
        "motion": motion,
    })
}

pub fn manifest_node_set(manifest: &Value) -> HashSet<String> {
    manifest_node_names(manifest).into_iter().collect()
}

/// Strict canonical manifest normalization for API writes.
pub fn normalize_manifest(value: &Value) -> Result<Value, String> {
    normalize_manifest_inner(value, false)
}

/// Import-time normalization tolerates `nodes: [..]` arrays and converts
/// them into the canonical `nodes` object map without touching the source file.
pub fn normalize_manifest_for_import(value: &Value) -> Result<Value, String> {
    normalize_manifest_inner(value, true)
}

fn normalize_manifest_inner(
    value: &Value,
    allow_nodes_array: bool,
) -> Result<Value, String> {
    let obj = value
        .as_object()
        .ok_or_else(|| "manifest 必须是 JSON 对象".to_string())?;
    let mut out = Map::new();

    let nodes_value = obj
        .get("nodes")
        .ok_or_else(|| "manifest.nodes 必须为对象（节点名 → {label,...}）".to_string())?;
    let nodes_obj: Map<String, Value> = match nodes_value {
        Value::Object(map) => map.clone(),
        Value::Array(items) if allow_nodes_array => {
            let mut map = Map::new();
            for item in items {
                let Some(name) = item.as_str() else {
                    return Err("manifest.nodes 数组只能包含非空节点名".to_string());
                };
                if name.trim().is_empty() {
                    return Err("manifest.nodes 节点名不能为空".to_string());
                }
                map.insert(name.to_string(), json!({ "label": name }));
            }
            map
        }
        Value::Array(_) => {
            return Err(
                "manifest.nodes 必须为对象映射（节点名 → {label,...}），不支持数组形式".to_string(),
            );
        }
        _ => return Err("manifest.nodes 必须为对象映射（节点名 → {label,...}）".to_string()),
    };
    let mut norm_nodes = Map::new();
    for (raw_name, info) in nodes_obj {
        let name = raw_name.trim().to_string();
        if name.is_empty() {
            return Err("manifest.nodes 节点名不能为空".to_string());
        }
        let mut info_obj = info
            .as_object()
            .cloned()
            .ok_or_else(|| format!("manifest.nodes.{name} 必须为对象（含 label）"))?;
        let label = match info_obj.get("label") {
            Some(Value::String(s)) => {
                let trimmed = s.trim();
                if trimmed.is_empty() {
                    name.clone()
                } else {
                    trimmed.to_string()
                }
            }
            Some(Value::Null) | None => name.clone(),
            Some(_) => return Err(format!("manifest.nodes.{name}.label 必须为字符串")),
        };
        info_obj.insert("label".to_string(), Value::String(label));
        norm_nodes.insert(name, Value::Object(info_obj));
    }
    out.insert("nodes".to_string(), Value::Object(norm_nodes));

    if let Some(v) = obj.get("motions") {
        match v {
            Value::Null => {
                out.insert("motions".to_string(), json!([]));
            }
            Value::Array(arr) => {
                for (i, item) in arr.iter().enumerate() {
                    let m = item
                        .as_object()
                        .ok_or_else(|| format!("manifest.motions[{i}] 必须是对象"))?;
                    match m.get("node") {
                        Some(Value::String(s)) if !s.trim().is_empty() => {}
                        Some(_) => {
                            return Err(format!("manifest.motions[{i}].node 必须为非空字符串"))
                        }
                        None => return Err(format!("manifest.motions[{i}] 缺少 node")),
                    }
                    match m.get("type") {
                        Some(Value::String(s)) if !s.trim().is_empty() => {}
                        Some(_) => {
                            return Err(format!("manifest.motions[{i}].type 必须为非空字符串"))
                        }
                        None => return Err(format!("manifest.motions[{i}] 缺少 type")),
                    }
                }
                out.insert("motions".to_string(), v.clone());
            }
            _ => return Err("manifest.motions 必须为数组".to_string()),
        }
    }

    if let Some(v) = obj.get("explode") {
        match v {
            Value::Null => {
                out.insert("explode".to_string(), json!({}));
            }
            Value::Object(_) => {
                out.insert("explode".to_string(), v.clone());
            }
            _ => return Err("manifest.explode 必须为对象".to_string()),
        }
    }

    if let Some(v) = obj.get("assembly_steps") {
        match v {
            Value::Null => {
                out.insert("assembly_steps".to_string(), json!([]));
            }
            Value::Array(arr) => {
                for (i, item) in arr.iter().enumerate() {
                    if !item.is_string() {
                        return Err(format!("manifest.assembly_steps[{i}] 必须为字符串"));
                    }
                }
                out.insert("assembly_steps".to_string(), v.clone());
            }
            _ => return Err("manifest.assembly_steps 必须为字符串数组".to_string()),
        }
    }

    if let Some(v) = obj.get("groups") {
        match v {
            Value::Null => {
                out.insert("groups".to_string(), json!({}));
            }
            Value::Object(map) => {
                for (group, members) in map {
                    let Some(arr) = members.as_array() else {
                        return Err(format!("manifest.groups.{group} 必须为节点名数组"));
                    };
                    if arr.iter().any(|item| !item.is_string()) {
                        return Err(format!("manifest.groups.{group} 必须为节点名数组"));
                    }
                }
                out.insert("groups".to_string(), v.clone());
            }
            _ => return Err("manifest.groups 必须为对象".to_string()),
        }
    }

    if let Some(v) = obj.get("dimensions_mm") {
        match v {
            Value::Null => {}
            Value::Array(arr) => {
                if arr.len() != 3
                    || arr
                        .iter()
                        .any(|item| item.as_f64().map(|n| n.is_finite()).unwrap_or(false) == false)
                {
                    return Err("manifest.dimensions_mm 必须是三个有限数字".to_string());
                }
                out.insert("dimensions_mm".to_string(), v.clone());
            }
            _ => return Err("manifest.dimensions_mm 必须是三个有限数字".to_string()),
        }
    }

    if let Some(v) = obj.get("scale_to_unit") {
        match v {
            Value::Null => {
                out.insert("scale_to_unit".to_string(), Value::Null);
            }
            _ => {
                let Some(n) = v.as_f64() else {
                    return Err("manifest.scale_to_unit 必须为正数".to_string());
                };
                if !n.is_finite() || n <= 0.0 {
                    return Err("manifest.scale_to_unit 必须为正数".to_string());
                }
                out.insert("scale_to_unit".to_string(), v.clone());
            }
        }
    }

    if let Some(v) = obj.get("primitive") {
        match v {
            Value::Null => {}
            Value::Object(map) => {
                if let Some(unit) = map.get("unit") {
                    if !unit.is_string() {
                        return Err("manifest.primitive.unit 必须为字符串".to_string());
                    }
                }
                if let Some(root) = map.get("root") {
                    if !root.is_object() {
                        return Err("manifest.primitive.root 必须为对象".to_string());
                    }
                }
                out.insert("primitive".to_string(), v.clone());
            }
            _ => return Err("manifest.primitive 必须为对象".to_string()),
        }
    }

    if let Some(v) = obj.get("geometry") {
        match v {
            Value::Null => {}
            Value::Object(_) => {
                let mut probe = out.clone();
                probe.insert("geometry".to_string(), v.clone());
                probe.insert(
                    "nodes".to_string(),
                    out.get("nodes").cloned().unwrap_or_else(|| json!({})),
                );
                let errors = validate_geometry_manifest(&Value::Object(probe));
                if !errors.is_empty() {
                    return Err(errors.join("；"));
                }
                out.insert("geometry".to_string(), v.clone());
            }
            _ => return Err("manifest.geometry 必须为对象".to_string()),
        }
    }

    if let Some(v) = obj.get("kinematics") {
        match v {
            Value::Null => {}
            Value::Object(_) => {
                let probe = json!({
                    "nodes": out.get("nodes").cloned().unwrap_or_else(|| json!({})),
                    "kinematics": v,
                });
                let errors = validate_kinematics_structure(&probe);
                if !errors.is_empty() {
                    return Err(errors.join("；"));
                }
                out.insert("kinematics".to_string(), v.clone());
            }
            _ => return Err("manifest.kinematics 必须为对象".to_string()),
        }
    }

    const KNOWN_KEYS: &[&str] = &[
        "nodes",
        "motions",
        "explode",
        "assembly_steps",
        "groups",
        "dimensions_mm",
        "scale_to_unit",
        "primitive",
        "geometry",
        "kinematics",
    ];
    for (key, value) in obj {
        if key == "experiment" {
            // 教学文案/实验定义曾经错误地写进 manifest；实验定义只保留在
            // assets3d/experiments/*.json，manifest 只描述三维资产本身。
            continue;
        }
        if !KNOWN_KEYS.contains(&key.as_str()) && !out.contains_key(key) {
            out.insert(key.clone(), value.clone());
        }
    }
    Ok(Value::Object(out))
}

fn vec3_of(value: Option<&Value>) -> Option<[f64; 3]> {
    let arr = value?.as_array()?;
    if arr.len() != 3 {
        return None;
    }
    let mut out = [0.0; 3];
    for (index, item) in arr.iter().enumerate() {
        let value = item.as_f64()?;
        if !value.is_finite() {
            return None;
        }
        out[index] = value;
    }
    Some(out)
}

fn distance(a: [f64; 3], b: [f64; 3]) -> f64 {
    ((a[0] - b[0]).powi(2) + (a[1] - b[1]).powi(2) + (a[2] - b[2]).powi(2)).sqrt()
}

fn valid_geometry_key(key: &str) -> bool {
    let mut chars = key.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    first.is_ascii_lowercase()
        && (2..=41).contains(&key.chars().count())
        && chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
}

/// Validate the optional `manifest.geometry` declaration. The declaration is a
/// compact, data-only contract shared by the browser geometry adapter and the
/// experiment config validator; it never contains teaching copy.
pub fn validate_geometry_manifest(manifest: &Value) -> Vec<String> {
    let mut errors = Vec::new();
    let Some(spec) = manifest.get("geometry").and_then(|v| v.as_object()) else {
        return vec!["manifest.geometry 必须为对象".to_string()];
    };
    let adapter = spec.get("adapter").and_then(|v| v.as_str()).unwrap_or("");
    if !matches!(adapter, "four_bar" | "crank_slider" | "parallelogram") {
        errors.push("geometry.adapter 必须是 four_bar / crank_slider / parallelogram".to_string());
        return errors;
    }

    let parameters = match spec.get("parameters") {
        Some(Value::Array(items)) => items,
        Some(_) => {
            errors.push("geometry.parameters 必须是数组".to_string());
            return errors;
        }
        None => {
            errors.push("geometry.parameters 至少需要一个几何参数".to_string());
            return errors;
        }
    };
    let mut keys = HashSet::new();
    for (index, item) in parameters.iter().enumerate() {
        let where_label = format!("geometry.parameters[{index}]");
        let Some(obj) = item.as_object() else {
            errors.push(format!("{where_label} 必须是对象"));
            continue;
        };
        let allowed = ["key", "label", "unit", "default", "min", "max", "step", "link"];
        for key in obj.keys() {
            if !allowed.contains(&key.as_str()) {
                errors.push(format!("{where_label} 包含不允许的字段：{key}"));
            }
        }
        let Some(key) = obj.get("key").and_then(|v| v.as_str()) else {
            errors.push(format!("{where_label}.key 必须是小写字母/数字/下划线"));
            continue;
        };
        if !valid_geometry_key(key) {
            errors.push(format!("{where_label}.key 必须是小写字母/数字/下划线"));
        } else if !keys.insert(key.to_string()) {
            errors.push(format!("geometry.parameters key 重复：{key}"));
        }
        if obj
            .get("label")
            .and_then(|v| v.as_str())
            .map(|s| s.trim().is_empty())
            .unwrap_or(true)
        {
            errors.push(format!("{where_label}.label 不能为空"));
        }
        if let Some(unit) = obj.get("unit") {
            if !unit.is_string() {
                errors.push(format!("{where_label}.unit 必须是字符串"));
            }
        }
        let minimum = obj.get("min").and_then(|v| v.as_f64());
        let maximum = obj.get("max").and_then(|v| v.as_f64());
        let default = obj.get("default").and_then(|v| v.as_f64());
        let step = obj.get("step").and_then(|v| v.as_f64());
        let (Some(minimum), Some(maximum), Some(default), Some(step)) =
            (minimum, maximum, default, step)
        else {
            errors.push(format!("{where_label} 的 min/max/default/step 必须为有限数字"));
            continue;
        };
        if !(minimum.is_finite() && maximum.is_finite() && default.is_finite() && step.is_finite()) {
            errors.push(format!("{where_label} 的 min/max/default/step 必须为有限数字"));
        } else if minimum >= maximum || step <= 0.0 || default < minimum || default > maximum {
            errors.push(format!("{where_label} 的范围无效"));
        }
    }

    if adapter == "four_bar" {
        let mode = spec.get("mode").and_then(|v| v.as_str()).unwrap_or("");
        if !matches!(mode, "crank_rocker" | "double_crank") {
            errors.push("geometry.mode 必须是 crank_rocker / double_crank".to_string());
        }
        match spec.get("branch").and_then(|v| v.as_i64()) {
            Some(1) | Some(-1) => {}
            _ => errors.push("geometry.branch 必须是 1 或 -1".to_string()),
        }
        match spec.get("input_angle_deg").and_then(|v| v.as_f64()) {
            Some(value) if value.is_finite() => {}
            _ => errors.push("geometry.input_angle_deg 必须是有限数字".to_string()),
        }
        let Some(links) = spec.get("links").and_then(|v| v.as_array()) else {
            errors.push("geometry.links 必须是三根杆的数组".to_string());
            return errors;
        };
        if links.len() != 3 {
            errors.push("geometry.links 必须恰好包含三根可动杆".to_string());
            return errors;
        }
        let mut lengths = [0.0f64; 3];
        let mut pivots = [[0.0f64; 3]; 3];
        let mut tips = [[0.0f64; 3]; 3];
        for (index, link) in links.iter().enumerate() {
            let where_label = format!("geometry.links[{index}]");
            let Some(obj) = link.as_object() else {
                errors.push(format!("{where_label} 必须是对象"));
                continue;
            };
            for field in ["id", "body", "node", "point_a", "point_b"] {
                if obj
                    .get(field)
                    .and_then(|v| v.as_str())
                    .map(|s| s.trim().is_empty())
                    .unwrap_or(true)
                {
                    errors.push(format!("{where_label}.{field} 必须是非空字符串"));
                }
            }
            if let Some(parameter) = obj.get("parameter") {
                let Some(key) = parameter.as_str() else {
                    errors.push(format!("{where_label}.parameter 必须是字符串"));
                    continue;
                };
                if !keys.contains(key) {
                    errors.push(format!("{where_label}.parameter 引用了未声明的几何参数「{key}」"));
                }
            }
            let source_pivot = vec3_of(obj.get("source_pivot"));
            let source_tip = vec3_of(obj.get("source_tip"));
            let target_pivot = vec3_of(obj.get("target_pivot"));
            let target_tip = vec3_of(obj.get("target_tip"));
            let (Some(source_pivot), Some(source_tip), Some(target_pivot), Some(target_tip)) =
                (source_pivot, source_tip, target_pivot, target_tip)
            else {
                errors.push(format!("{where_label} 的 source_*/target_* 必须是三个有限数字"));
                continue;
            };
            pivots[index] = source_pivot;
            tips[index] = source_tip;
            let source_length = obj.get("source_length").and_then(|v| v.as_f64());
            let length = obj.get("length").and_then(|v| v.as_f64());
            let (Some(source_length), Some(length)) = (source_length, length) else {
                errors.push(format!("{where_label}.source_length/length 必须为有限数字"));
                continue;
            };
            if !(source_length.is_finite() && length.is_finite())
                || source_length <= 0.0
                || length <= 0.0
            {
                errors.push(format!("{where_label} 杆长必须为正数"));
                continue;
            }
            let measured_source = distance(source_pivot, source_tip);
            let measured_target = distance(target_pivot, target_tip);
            let tolerance = |value: f64| (value * 0.002).max(0.05);
            if (source_length - measured_source).abs() > tolerance(measured_source) {
                errors.push(format!("{where_label}.source_length 与源铰点距离不一致"));
            }
            if (length - measured_target).abs() > tolerance(measured_target) {
                errors.push(format!("{where_label}.length 与目标铰点距离不一致"));
            }
            lengths[index] = length;
        }
        if errors.is_empty() {
            let frame = distance(pivots[0], pivots[2]);
            let [l0, l1, l2] = lengths;
            if frame <= 0.0 {
                errors.push("geometry 机架长度必须为正数".to_string());
            } else if mode == "crank_rocker" {
                if l0 > l1.min(l2).min(frame) + 1e-6 {
                    errors.push("曲柄摇杆机构的曲柄必须是最短杆".to_string());
                }
                let longest = l1.max(l2).max(frame);
                if l0 + longest > l1 + l2 + frame - longest + 1e-6 {
                    errors.push("曲柄摇杆机构不满足 Grashof 条件".to_string());
                }
            } else if mode == "double_crank" {
                // 双曲柄：最短杆为机架且满足 Grashof 条件（最短+最长 <= 其余两杆之和）。
                if frame > l0.min(l1).min(l2) + 1e-6 {
                    errors.push("双曲柄机构的机架必须是最短杆".to_string());
                }
                let longest = l0.max(l1).max(l2);
                if frame + longest > l0 + l1 + l2 - longest + 1e-6 {
                    errors.push("双曲柄机构不满足 Grashof 条件".to_string());
                }
            }
            if frame > 0.0 {
                // 整周可装配性：B 到 D 的距离范围 [|f-r1|, f+r1] 必须落在 [|r2-r3|, r2+r3]
                let d_min = (frame - l0).abs();
                let d_max = frame + l0;
                if d_max > l1 + l2 + 1e-6 {
                    errors.push("geometry 当前杆长无法整周装配（曲柄端最大距离超过连杆+连架杆之和）".to_string());
                }
                if d_min < (l1 - l2).abs() - 1e-6 {
                    errors.push("geometry 当前杆长无法整周装配（曲柄端最小距离小于两杆长度差）".to_string());
                }
            }
        }
    }

    if matches!(adapter, "crank_slider" | "parallelogram")
        && !matches!(manifest.get("primitive"), Some(Value::Object(_)))
    {
        errors.push(format!("geometry.adapter={adapter} 需要参数化 primitive 资产"));
    }

    errors
}

fn number_array_2d(value: &Value) -> Option<(f64, f64)> {
    let arr = value.as_array()?;
    if arr.len() < 2 {
        return None;
    }
    let x = arr.first()?.as_f64()?;
    let y = arr.get(1)?.as_f64()?;
    if !x.is_finite() || !y.is_finite() {
        return None;
    }
    Some((x, y))
}

/// Structural validation of `manifest.kinematics` (supported constraints,
/// bodies/points references). Solver/runtime feasibility is checked separately
/// in `experiments::config`.
pub fn validate_kinematics_structure(manifest: &Value) -> Vec<String> {
    let mut errors: Vec<String> = Vec::new();
    let Some(spec) = manifest.get("kinematics").and_then(|v| v.as_object()) else {
        return vec!["运动学实验要求 manifest 含 kinematics 约束图".to_string()];
    };
    let node_names: HashSet<String> = manifest
        .get("nodes")
        .and_then(|v| v.as_object())
        .map(|m| m.keys().cloned().collect())
        .unwrap_or_default();

    let bodies = spec.get("bodies").and_then(|v| v.as_array());
    let mut body_ids: HashSet<String> = HashSet::new();
    if let Some(list) = bodies {
        if list.is_empty() {
            errors.push("kinematics.bodies 不能为空".to_string());
        }
        for (index, body) in list.iter().enumerate() {
            let Some(obj) = body.as_object() else {
                errors.push(format!("kinematics.bodies[{index}] 必须是对象"));
                continue;
            };
            let Some(body_id) = obj
                .get("id")
                .and_then(|v| v.as_str())
                .filter(|s| !s.is_empty())
            else {
                errors.push(format!("kinematics.bodies[{index}].id 无效"));
                continue;
            };
            if !body_ids.insert(body_id.to_string()) {
                errors.push(format!("kinematics.bodies 的 id 重复：{body_id}"));
            }
            let Some(node) = obj
                .get("node")
                .and_then(|v| v.as_str())
                .filter(|s| !s.is_empty())
            else {
                errors.push(format!("构件 {body_id} 缺少 node 节点名"));
                continue;
            };
            if !node_names.is_empty() && !node_names.contains(node) {
                errors.push(format!(
                    "构件 {body_id} 引用的节点「{node}」不在 manifest.nodes 中"
                ));
            }
        }
    } else {
        errors.push("kinematics.bodies 不能为空".to_string());
    }

    let mut point_keys: HashSet<String> = HashSet::new();
    match spec.get("points") {
        Some(Value::Object(points)) => {
            for (body_id, point_map) in points {
                if !body_ids.contains(body_id) {
                    errors.push(format!("kinematics.points 引用了不存在的构件「{body_id}」"));
                    continue;
                }
                let Some(point_obj) = point_map.as_object() else {
                    errors.push(format!("kinematics.points.{body_id} 必须是对象"));
                    continue;
                };
                for (name, coord) in point_obj {
                    let Some(arr) = coord.as_array() else {
                        errors.push(format!("运动学点 {body_id}.{name} 必须是 [x,y] 或 [x,y,z]"));
                        continue;
                    };
                    if arr.len() != 2 && arr.len() != 3 {
                        errors.push(format!("运动学点 {body_id}.{name} 必须是 [x,y] 或 [x,y,z]"));
                        continue;
                    }
                    if arr
                        .iter()
                        .any(|item| item.as_f64().map(|n| n.is_finite()).unwrap_or(false) == false)
                    {
                        errors.push(format!("运动学点 {body_id}.{name} 坐标必须是有限数字"));
                        continue;
                    }
                    point_keys.insert(format!("{body_id}.{name}"));
                }
            }
        }
        Some(_) => errors.push("kinematics.points 必须是对象".to_string()),
        None => errors.push("kinematics.points 必须是对象".to_string()),
    }

    let point_ok = |reference: Option<&Value>, where_label: &str, errors: &mut Vec<String>| {
        let Some(raw) = reference.and_then(|v| v.as_str()) else {
            errors.push(format!("{where_label} 的点引用格式应为 构件.点"));
            return;
        };
        let Some((body_id, _name)) = raw.split_once('.') else {
            errors.push(format!("{where_label} 的点引用格式应为 构件.点"));
            return;
        };
        if body_id.is_empty() || raw.ends_with('.') {
            errors.push(format!("{where_label} 的点引用格式应为 构件.点"));
            return;
        }
        if !body_ids.contains(body_id) {
            errors.push(format!("{where_label} 引用了不存在的构件「{body_id}」"));
        } else if !point_keys.contains(raw) {
            errors.push(format!("{where_label} 引用了不存在的点「{raw}」"));
        }
    };

    match spec.get("constraints") {
        Some(Value::Array(constraints)) => {
            for (index, constraint) in constraints.iter().enumerate() {
                let Some(c) = constraint.as_object() else {
                    errors.push(format!("约束[{index}] 必须是对象"));
                    continue;
                };
                let Some(ctype) = c.get("type").and_then(|v| v.as_str()) else {
                    errors.push(format!("约束[{index}] 类型「None」不被现有求解器支持"));
                    continue;
                };
                match ctype {
                    "revolute" | "distance" => {
                        point_ok(c.get("a"), &format!("约束[{index}].a"), &mut errors);
                        point_ok(c.get("b"), &format!("约束[{index}].b"), &mut errors);
                    }
                    "prismatic" => {
                        let body = c.get("body").and_then(|v| v.as_str()).unwrap_or("");
                        if !body_ids.contains(body) {
                            errors.push(format!("约束[{index}].body 引用了不存在的构件「{body}」"));
                        }
                        match c.get("line").and_then(|v| v.as_object()) {
                            None => errors.push(format!("约束[{index}].line 缺失")),
                            Some(line) => {
                                let through = line.get("through").and_then(|v| v.as_array());
                                let axis = line.get("axis").and_then(|v| v.as_array());
                                if through.map(|a| a.len() < 2).unwrap_or(true)
                                    || through
                                        .map(|a| {
                                            a.iter().take(2).any(|v| {
                                                v.as_f64().map(|n| n.is_finite()).unwrap_or(false)
                                                    == false
                                            })
                                        })
                                        .unwrap_or(false)
                                {
                                    errors.push(format!("约束[{index}].line.through 无效"));
                                }
                                match axis {
                                    None => errors.push(format!("约束[{index}].line.axis 无效")),
                                    Some(arr) if arr.len() < 2 => {
                                        errors.push(format!("约束[{index}].line.axis 无效"))
                                    }
                                    Some(arr) => {
                                        match number_array_2d(&Value::Array(arr.clone())) {
                                            None => errors.push(format!(
                                                "约束[{index}].line.axis 必须是数字"
                                            )),
                                            Some((ax0, ax1)) => {
                                                if ax0.abs() < 1e-12 && ax1.abs() < 1e-12 {
                                                    errors.push(format!(
                                                        "约束[{index}] 导路方向退化"
                                                    ));
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        if let Some(point) = c.get("point").and_then(|v| v.as_str()) {
                            if !point.is_empty() {
                                point_ok(
                                    Some(&Value::String(format!("{body}.{point}"))),
                                    &format!("约束[{index}].point"),
                                    &mut errors,
                                );
                            }
                        }
                    }
                    "gear" | "belt" => {
                        for field in ["a", "b"] {
                            let id = c.get(field).and_then(|v| v.as_str()).unwrap_or("");
                            if !body_ids.contains(id) {
                                errors.push(format!("约束[{index}].{field} 引用了不存在的构件"));
                            }
                        }
                    }
                    "screw" => {
                        let id = c.get("body").and_then(|v| v.as_str()).unwrap_or("");
                        if !body_ids.contains(id) {
                            errors.push(format!("约束[{index}].body 引用了不存在的构件"));
                        }
                    }
                    "cam" => {
                        for field in ["follower", "driver"] {
                            let id = c.get(field).and_then(|v| v.as_str()).unwrap_or("");
                            if !body_ids.contains(id) {
                                errors.push(format!("约束[{index}].{field} 引用了不存在的构件"));
                            }
                        }
                    }
                    "fixed" => {
                        let id = c.get("body").and_then(|v| v.as_str()).unwrap_or("");
                        if !body_ids.contains(id) {
                            errors.push(format!("约束[{index}].body 引用了不存在的构件"));
                        }
                    }
                    other => {
                        errors.push(format!("约束[{index}] 类型「{other}」不被现有求解器支持"))
                    }
                }
            }
        }
        Some(_) => errors.push("kinematics.constraints 必须是数组".to_string()),
        None => errors.push("kinematics.constraints 必须是数组".to_string()),
    }

    if let Some(drivers) = spec.get("drivers").and_then(|v| v.as_array()) {
        for (index, driver) in drivers.iter().enumerate() {
            let Some(d) = driver.as_object() else {
                errors.push(format!("kinematics.drivers[{index}] 必须是对象"));
                continue;
            };
            let body = d.get("body").and_then(|v| v.as_str()).unwrap_or("");
            if !body_ids.contains(body) {
                errors.push(format!("驱动引用了不存在的构件「{body}」"));
            }
            let dtype = d.get("type").and_then(|v| v.as_str()).unwrap_or("");
            match dtype {
                "angle" => {
                    let rpm = d.get("rpm").and_then(|v| v.as_f64());
                    if rpm.map(|v| !v.is_finite() || v <= 0.0).unwrap_or(true) {
                        errors.push("角度驱动 rpm 必须为正数".to_string());
                    }
                }
                "linear" => {
                    let speed = d.get("mm_per_s").and_then(|v| v.as_f64());
                    if speed.map(|v| !v.is_finite() || v == 0.0).unwrap_or(true) {
                        errors.push("线性驱动 mm_per_s 必须是非零有限数".to_string());
                    }
                }
                other => errors.push(format!("未知驱动类型：{other}")),
            }
        }
    } else {
        errors.push("kinematics.drivers 必须是数组".to_string());
    }

    errors
}
