use serde_json::{json, Map, Value};

fn round2(value: f64) -> f64 {
    (value * 100.0).round() / 100.0
}

fn parse_number(value: Option<&Value>) -> Option<f64> {
    match value? {
        Value::Number(n) => {
            let v = n.as_f64()?;
            if v.is_finite() {
                Some(v)
            } else {
                None
            }
        }
        Value::String(s) => {
            let v = s.trim().parse::<f64>().ok()?;
            if v.is_finite() {
                Some(v)
            } else {
                None
            }
        }
        _ => None,
    }
}

/// Deterministic grading for experiment prediction/analysis questions.
/// Number questions use tolerance, choice questions exact match, and text
/// questions stay manual (teacher review).
pub fn auto_grade(config: &Value, prediction: &Value, analysis: &Value) -> Value {
    let questions = config.get("questions").and_then(|v| v.as_object());
    let mut earned = 0.0f64;
    let mut total = 0.0f64;
    let mut manual_points = 0.0f64;
    let mut items: Vec<Value> = Vec::new();

    for (group_name, answers) in [("prediction", prediction), ("analysis", analysis)] {
        let Some(group) = questions
            .and_then(|q| q.get(group_name))
            .and_then(|v| v.as_array())
        else {
            continue;
        };
        let answer_obj = answers.as_object();
        for q in group {
            let Some(qobj) = q.as_object() else {
                continue;
            };
            let key = qobj
                .get("key")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let qtype = qobj
                .get("type")
                .and_then(|v| v.as_str())
                .unwrap_or("text")
                .to_string();
            let points = qobj
                .get("points")
                .and_then(|v| v.as_f64())
                .map(|v| if v.is_finite() { v } else { 0.0 })
                .unwrap_or(10.0);
            let given = answer_obj
                .and_then(|a| a.get(&key))
                .cloned()
                .unwrap_or(Value::Null);
            let correct: Option<bool>;
            let feedback: String;
            let expected_value: Value;

            match qtype.as_str() {
                "number" => {
                    total += points;
                    let expected = qobj.get("expected").and_then(|v| v.as_f64()).unwrap_or(0.0);
                    let tolerance = qobj
                        .get("tolerance")
                        .and_then(|v| v.as_f64())
                        .unwrap_or(0.0);
                    let given_num = parse_number(Some(&given));
                    let is_correct = match given_num {
                        Some(value) => (value - expected).abs() <= tolerance + 1e-9,
                        None => false,
                    };
                    correct = Some(is_correct);
                    if is_correct {
                        earned += points;
                        feedback = format!("数值在容差 ±{} 内", tolerance);
                    } else {
                        feedback = format!("与参考答案偏差超过容差 ±{}", tolerance);
                    }
                    expected_value = qobj.get("expected").cloned().unwrap_or(Value::Null);
                }
                "choice" => {
                    total += points;
                    let expected = qobj
                        .get("expected")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .trim()
                        .to_string();
                    let given_text = given
                        .as_str()
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default();
                    let is_correct = given.as_str().is_some() && given_text == expected;
                    correct = Some(is_correct);
                    if is_correct {
                        earned += points;
                        feedback = "选项正确".to_string();
                    } else {
                        feedback = "选项不正确".to_string();
                    }
                    expected_value = qobj.get("expected").cloned().unwrap_or(Value::Null);
                }
                _ => {
                    manual_points += points;
                    feedback = "文字题由教师评阅".to_string();
                    correct = None;
                    expected_value = Value::Null;
                }
            }

            let mut item = Map::new();
            item.insert("group".into(), json!(group_name));
            item.insert("key".into(), json!(key));
            item.insert("type".into(), json!(qtype));
            item.insert("points".into(), json!(points));
            item.insert("given".into(), given);
            item.insert("expected".into(), expected_value);
            item.insert(
                "correct".into(),
                match correct {
                    Some(v) => json!(v),
                    None => Value::Null,
                },
            );
            item.insert("feedback".into(), json!(feedback));
            items.push(Value::Object(item));
        }
    }

    let score = if total > 0.0 {
        let raw = (earned / total * 100.0).clamp(0.0, 100.0);
        json!(round2(raw))
    } else {
        Value::Null
    };
    json!({
        "score": score,
        "earned_points": round2(earned),
        "auto_total_points": round2(total),
        "manual_points": round2(manual_points),
        "items": items,
    })
}
