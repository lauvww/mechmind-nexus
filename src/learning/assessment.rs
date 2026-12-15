use std::collections::{BTreeSet, HashMap};
use std::time::Instant;

use axum::extract::{Path, Query, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::Deserialize;
use serde_json::{json, Value};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::courses::{can_edit_course, ensure_course_visible, get_course_by_uuid, Course};
use crate::db::now_iso;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::infra::llm::{record_usage, ChatMessage};

const EMA_ALPHA: f64 = 0.4;
const WEAK_THRESHOLD: f64 = 0.6;
const FULL_SCORE_RATIO: f64 = 0.999;
const SHORT_CORRECT_RATIO: f64 = 0.5;

const GRADING_SYSTEM_PROMPT: &str = "你是一名严谨、公正的机械类专业教学评测专家，具备机械工程及相关工程技术领域的专业知识和教学评价经验。\n请依据题目、参考答案和评分要点，对学生的简答进行客观评价，并给出合理分数和针对性反馈。\n只输出符合以下结构的 JSON，不得输出其他文字：\n{\"score_ratio\": 0.0, \"matched_points\": [\"命中的要点\"], \"missing_points\": [\"缺失的要点\"], \"feedback\": \"针对性反馈\"}\n评分规则：\n1. 内容正确：依据专业概念、基本原理和技术事实判断答案，不以关键词是否完全一致作为评分依据。\n2. 要点覆盖：完整覆盖且表述正确的要点得相应分数，部分正确或解释不完整给予合理部分分数。\n3. 专业准确：关注专业术语、公式、符号、单位及技术逻辑的准确性；存在实质性错误的对应要点不得分。\n4. 评分公正：不同但含义正确的表达应视为有效答案。\n5. 错误处理：答非所问、核心概念错误或编造关键专业知识的，根据错误程度扣分；完全无关或没有有效作答时记 0 分。\n6. 评分依据：matched_points 只记录学生实际正确覆盖的要点，missing_points 只记录未覆盖或存在实质性错误的要点，不得虚构学生的作答内容。\n7. 反馈要求：简明指出正确之处、主要遗漏或错误以及改进方向。\n8. 分数范围：score_ratio 必须为 0~1 之间的数值。\n9. 信息不足：评分要点或参考答案无法支持可靠判断时，不得自行编造评分标准。";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/assess/attempts", post(submit_attempt).get(list_attempts))
        .route("/assess/attempts/{attempt_id}", get(get_attempt))
        .route("/assess/mastery", get(get_mastery))
}

#[derive(Debug, Clone, sqlx::FromRow)]
pub(crate) struct QuizItemRow {
    pub id: i64,
    pub course_id: i64,
    pub kp_id: Option<i64>,
    pub resource_id: Option<i64>,
    pub question_type: String,
    pub stem: String,
    pub options_json: String,
    pub answer: String,
    pub explanation: String,
    pub difficulty: String,
}

impl QuizItemRow {
    pub fn options(&self) -> Vec<String> {
        serde_json::from_str::<Vec<String>>(&self.options_json).unwrap_or_default()
    }
}

pub(crate) async fn fetch_quiz_item(
    pool: &sqlx::SqlitePool,
    item_id: i64,
) -> ApiResult<Option<QuizItemRow>> {
    let row = sqlx::query_as::<_, QuizItemRow>(
        "SELECT id, course_id, kp_id, resource_id, question_type, stem, options_json, answer, explanation, difficulty \
         FROM quiz_items WHERE id = ?",
    )
    .bind(item_id)
    .fetch_optional(pool)
    .await?;
    Ok(row)
}

#[derive(Debug, Deserialize)]
pub(crate) struct AnswerInput {
    pub quiz_item_id: i64,
    #[serde(default)]
    pub answer: String,
}

#[derive(Debug, Deserialize)]
struct AttemptRequest {
    course_uuid: Option<String>,
    resource_id: Option<i64>,
    task_id: Option<i64>,
    answers: Option<Vec<AnswerInput>>,
}

pub(crate) fn normalize_answer(value: &str) -> String {
    value
        .trim()
        .to_lowercase()
        .chars()
        .filter(|c| {
            !c.is_whitespace()
                && !matches!(
                    c,
                    '。' | '，'
                        | ','
                        | '.'
                        | ';'
                        | '；'
                        | ':'
                        | '：'
                        | '、'
                        | '"'
                        | '\''
                        | '“'
                        | '”'
                        | '‘'
                        | '’'
                        | '('
                        | ')'
                        | '（'
                        | '）'
                        | '['
                        | ']'
                        | '【'
                        | '】'
                )
        })
        .collect()
}

fn option_key(value: &str, options: &[String]) -> String {
    let raw = normalize_answer(value);
    if raw.is_empty() {
        return String::new();
    }
    let chars: Vec<char> = raw.chars().collect();
    if chars.len() == 1 && chars[0].is_ascii_alphabetic() && !options.is_empty() {
        let index = (chars[0] as u8 - b'a') as usize;
        if index < options.len() {
            return normalize_answer(&options[index]);
        }
    }
    raw
}

fn is_true_word(word: &str) -> bool {
    matches!(
        word,
        "true" | "t" | "对" | "正确" | "是" | "yes" | "y" | "1"
    )
}

fn is_false_word(word: &str) -> bool {
    matches!(
        word,
        "false" | "f" | "错" | "错误" | "否" | "no" | "n" | "0"
    )
}

pub(crate) fn grade_objective(item: &QuizItemRow, answer: &str) -> (bool, String) {
    let expected = item.answer.clone();
    let options = item.options();
    match item.question_type.as_str() {
        "true_false" => {
            let given = normalize_answer(answer);
            let truth = normalize_answer(&expected);
            if !is_true_word(&given) && !is_false_word(&given) {
                return (false, format!("答案「{answer}」不是有效判断值"));
            }
            let correct = is_true_word(&given) == is_true_word(&truth);
            if correct {
                (true, "判断正确".to_string())
            } else {
                (false, format!("正确答案是「{expected}」"))
            }
        }
        "multi_choice" => {
            let split = |text: &str| -> BTreeSet<String> {
                text.split(|c: char| {
                    c.is_whitespace() || matches!(c, ',' | '，' | '、' | ';' | '；')
                })
                .map(|part| part.trim())
                .filter(|part| !part.is_empty())
                .map(|part| option_key(part, &options))
                .filter(|part| !part.is_empty())
                .collect()
            };
            let given = split(answer);
            let truth = split(&expected);
            let correct = !given.is_empty() && given == truth;
            if correct {
                (true, "选择正确".to_string())
            } else {
                (false, format!("正确答案是「{expected}」"))
            }
        }
        _ => {
            let given = option_key(answer, &options);
            let truth = option_key(&expected, &options);
            let correct = !given.is_empty() && given == truth;
            if correct {
                (true, "选择正确".to_string())
            } else {
                (false, format!("正确答案是「{expected}」"))
            }
        }
    }
}

pub(crate) fn extract_json_object(text: &str) -> Result<Value, String> {
    if text.trim().is_empty() {
        return Err("模型返回空内容".to_string());
    }
    let mut candidate = text.trim().to_string();
    if let Some(start) = candidate.find("```") {
        let after = &candidate[start + 3..];
        let after = after
            .strip_prefix("json")
            .unwrap_or(after)
            .strip_prefix("JSON")
            .unwrap_or(after);
        if let Some(end) = after.find("```") {
            candidate = after[..end].trim().to_string();
        }
    }
    match serde_json::from_str::<Value>(&candidate) {
        Ok(value) if value.is_object() => Ok(value),
        _ => {
            let start = candidate.find('{');
            let end = candidate.rfind('}');
            if let (Some(start), Some(end)) = (start, end) {
                if end > start {
                    if let Ok(value) = serde_json::from_str::<Value>(&candidate[start..=end]) {
                        if value.is_object() {
                            return Ok(value);
                        }
                    }
                }
            }
            Err("模型输出中找不到合法 JSON 对象".to_string())
        }
    }
}

fn parse_points(value: Option<&Value>) -> Vec<String> {
    match value {
        Some(Value::Array(items)) => items
            .iter()
            .filter_map(|v| v.as_str())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect(),
        Some(Value::String(s)) => s
            .split(|c: char| matches!(c, '、' | ',' | '，' | ';' | '；' | '\n'))
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect(),
        _ => Vec::new(),
    }
}

struct ShortGrade {
    ratio: f64,
    matched_points: Vec<String>,
    missing_points: Vec<String>,
    feedback: String,
}

async fn grade_short_answer_llm(
    state: &AppState,
    user_id: i64,
    run_id: Option<i64>,
    item: &QuizItemRow,
    answer: &str,
) -> Result<ShortGrade, ()> {
    let mut user_prompt = format!("【题目】{}\n【参考答案】{}\n", item.stem, item.answer);
    if !item.explanation.trim().is_empty() {
        user_prompt.push_str(&format!("【解析/评分要点】{}\n", item.explanation));
    }
    user_prompt.push_str(&format!("【学生作答】{answer}"));
    let messages = vec![
        ChatMessage {
            role: "system".into(),
            content: GRADING_SYSTEM_PROMPT.to_string(),
        },
        ChatMessage {
            role: "user".into(),
            content: user_prompt,
        },
    ];
    let resp = state
        .llm
        .complete(&state.db, &messages, Some(800))
        .await
        .map_err(|_| ())?;
    record_usage(
        &state.db,
        user_id,
        run_id,
        Some(resp.provider_id),
        &resp.model,
        &resp.usage,
    )
    .await;
    let parsed = extract_json_object(&resp.content).map_err(|_| ())?;
    let raw = parsed
        .get("score_ratio")
        .and_then(|v| {
            v.as_f64()
                .or_else(|| v.as_str().and_then(|s| s.trim().parse::<f64>().ok()))
        })
        .ok_or(())?;
    // Only accept a finite ratio in 0..=1. Out-of-range or differently scaled values
    // are a grading failure, not something to guess/coerce (which could award full marks).
    if !raw.is_finite() || !(0.0..=1.0).contains(&raw) {
        return Err(());
    }
    let ratio = raw;
    let matched_points = parse_points(parsed.get("matched_points"));
    let missing_points = parse_points(parsed.get("missing_points"));
    let feedback = parsed
        .get("feedback")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    Ok(ShortGrade {
        ratio: (ratio * 10000.0).round() / 10000.0,
        matched_points,
        missing_points,
        feedback,
    })
}

#[derive(sqlx::FromRow)]
struct ResourceCheckRow {
    course_id: i64,
    resource_type: String,
    status: String,
}

pub(crate) async fn run_assessment(
    state: &AppState,
    user: &AuthUser,
    course: &Course,
    resource_id: Option<i64>,
    answers: &[AnswerInput],
    source: &str,
    allow_unapproved: bool,
) -> ApiResult<Value> {
    if answers.is_empty() {
        return Err(ApiError::unprocessable("至少提交一道题的作答"));
    }
    let mut seen_ids: BTreeSet<i64> = BTreeSet::new();
    for answer in answers {
        if !seen_ids.insert(answer.quiz_item_id) {
            return Err(ApiError::unprocessable("同一题不能在一次提交里重复作答"));
        }
        if answer.answer.chars().count() > 4000 {
            return Err(ApiError::unprocessable("答案长度不能超过 4000 字"));
        }
    }

    if let Some(rid) = resource_id {
        let resource = sqlx::query_as::<_, ResourceCheckRow>(
            "SELECT course_id, resource_type, status FROM resources WHERE id = ?",
        )
        .bind(rid)
        .fetch_optional(&state.db)
        .await?
        .ok_or_else(|| ApiError::not_found("资源不存在"))?;
        if resource.course_id != course.id {
            return Err(ApiError::unprocessable("资源不属于该课程"));
        }
        if resource.resource_type != "quiz" {
            return Err(ApiError::unprocessable("只有测验资源可以提交作答"));
        }
        if user.role == "student" && resource.status != "approved" {
            return Err(ApiError::forbidden("该测验尚未通过审核"));
        }
    }

    let allowed_resource_ids: Vec<i64> = if let Some(rid) = resource_id {
        vec![rid]
    } else if allow_unapproved {
        sqlx::query_scalar(
            "SELECT id FROM resources WHERE course_id = ? AND resource_type = 'quiz'",
        )
        .bind(course.id)
        .fetch_all(&state.db)
        .await?
    } else {
        sqlx::query_scalar(
            "SELECT id FROM resources WHERE course_id = ? AND resource_type = 'quiz' AND status = 'approved'",
        )
        .bind(course.id)
        .fetch_all(&state.db)
        .await?
    };
    let allowed_set: std::collections::HashSet<i64> =
        allowed_resource_ids.iter().copied().collect();

    let mut item_map: HashMap<i64, QuizItemRow> = HashMap::new();
    let mut missing: Vec<i64> = Vec::new();
    for answer in answers {
        let item = fetch_quiz_item(&state.db, answer.quiz_item_id).await?;
        let valid = match &item {
            Some(item) => {
                item.course_id == course.id
                    && item
                        .resource_id
                        .map(|rid| allowed_set.contains(&rid))
                        .unwrap_or(false)
                    && resource_id
                        .map(|rid| item.resource_id == Some(rid))
                        .unwrap_or(true)
            }
            None => false,
        };
        match (valid, item) {
            (true, Some(item)) => {
                item_map.insert(item.id, item);
            }
            _ => missing.push(answer.quiz_item_id),
        }
    }
    if !missing.is_empty() {
        return Err(ApiError::unprocessable(format!(
            "以下题目不存在或不属于本资源：{:?}",
            missing
        )));
    }

    let expected_count: i64 = if let Some(rid) = resource_id {
        let (count,): (i64,) =
            sqlx::query_as("SELECT COUNT(*) FROM quiz_items WHERE resource_id = ?")
                .bind(rid)
                .fetch_one(&state.db)
                .await?;
        count
    } else {
        seen_ids.len() as i64
    };
    if expected_count <= 0 {
        return Err(ApiError::unprocessable("该资源下没有题目，无法批改"));
    }

    let started = Instant::now();
    let created_at = now_iso();
    let run_res = sqlx::query(
        "INSERT INTO agent_runs(user_id, run_type, status, question, created_at) VALUES (?, 'assess', 'running', '', ?)",
    )
    .bind(user.id)
    .bind(&created_at)
    .execute(&state.db)
    .await?;
    let run_id = run_res.last_insert_rowid();

    let mut details: Vec<Value> = Vec::new();
    let mut graded_count = 0i64;
    let mut pending_count = 0i64;
    let mut total_score_graded = 0.0f64;
    let mut kp_scores: HashMap<i64, Vec<f64>> = HashMap::new();
    let mut all_kp_ids: BTreeSet<Option<i64>> = BTreeSet::new();

    for answer in answers {
        let Some(item) = item_map.get(&answer.quiz_item_id) else {
            continue;
        };
        all_kp_ids.insert(item.kp_id);
        let given = answer.answer.clone();
        if item.question_type == "short_answer" {
            let norm_given = normalize_answer(&given);
            let norm_ref = normalize_answer(&item.answer);
            if !norm_given.is_empty() && norm_given == norm_ref {
                graded_count += 1;
                total_score_graded += 1.0;
                if let Some(kp_id) = item.kp_id {
                    kp_scores.entry(kp_id).or_default().push(1.0);
                }
                details.push(json!({
                    "quiz_item_id": item.id,
                    "kp_id": item.kp_id,
                    "question_type": item.question_type,
                    "stem": item.stem,
                    "answer": given,
                    "correct": true,
                    "score": 1.0,
                    "explanation": item.explanation,
                    "matched_points": ["与参考答案一致"],
                    "missing_points": [],
                    "feedback": "与参考答案一致",
                    "degraded": false,
                    "status": "graded",
                    "needs_review": false,
                    "graded": true,
                }));
                continue;
            }
            match grade_short_answer_llm(state, user.id, Some(run_id), item, &given).await {
                Ok(grade) => {
                    let correct = grade.ratio >= SHORT_CORRECT_RATIO;
                    graded_count += 1;
                    total_score_graded += grade.ratio;
                    if let Some(kp_id) = item.kp_id {
                        kp_scores.entry(kp_id).or_default().push(grade.ratio);
                    }
                    details.push(json!({
                        "quiz_item_id": item.id,
                        "kp_id": item.kp_id,
                        "question_type": item.question_type,
                        "stem": item.stem,
                        "answer": given,
                        "correct": correct,
                        "score": grade.ratio,
                        "explanation": item.explanation,
                        "matched_points": grade.matched_points,
                        "missing_points": grade.missing_points,
                        "feedback": grade.feedback,
                        "degraded": false,
                        "status": "graded",
                        "needs_review": false,
                        "graded": true,
                    }));
                }
                Err(()) => {
                    pending_count += 1;
                    details.push(json!({
                        "quiz_item_id": item.id,
                        "kp_id": item.kp_id,
                        "question_type": item.question_type,
                        "stem": item.stem,
                        "answer": given,
                        "correct": null,
                        "score": null,
                        "explanation": item.explanation,
                        "matched_points": [],
                        "missing_points": [],
                        "feedback": "简答题暂未完成自动批改，等待人工复核",
                        "degraded": false,
                        "status": "pending",
                        "needs_review": true,
                        "graded": false,
                    }));
                }
            }
        } else {
            let (correct, feedback) = grade_objective(item, &given);
            let ratio = if correct { 1.0 } else { 0.0 };
            graded_count += 1;
            total_score_graded += ratio;
            if let Some(kp_id) = item.kp_id {
                kp_scores.entry(kp_id).or_default().push(ratio);
            }
            details.push(json!({
                "quiz_item_id": item.id,
                "kp_id": item.kp_id,
                "question_type": item.question_type,
                "stem": item.stem,
                "answer": given,
                "correct": correct,
                "score": ratio,
                "explanation": item.explanation,
                "matched_points": [],
                "missing_points": [],
                "feedback": feedback,
                "degraded": false,
                "status": "graded",
                "needs_review": false,
                "graded": true,
            }));
        }
    }

    let overall: Option<f64> = if graded_count == 0 {
        None
    } else {
        let denominator = ((expected_count - pending_count) as f64).max(1.0);
        Some(((total_score_graded / denominator).clamp(0.0, 1.0) * 10000.0).round() / 10000.0)
    };

    let now = now_iso();
    let detail_json = serde_json::to_string(&details)
        .map_err(|e| ApiError::internal(format!("序列化作答明细失败：{e}")))?;
    let attempt_kp_id: Option<i64> = if all_kp_ids.len() == 1 {
        all_kp_ids.into_iter().next().flatten()
    } else {
        None
    };

    let mut tx = state.db.begin().await?;
    let mut mastery_changes: Vec<Value> = Vec::new();
    let mut kp_meta: HashMap<i64, (String, String)> = HashMap::new();
    for (kp_id, scores) in &kp_scores {
        let avg = (scores.iter().sum::<f64>() / scores.len() as f64 * 10000.0).round() / 10000.0;
        let safe_score = avg.clamp(0.0, 1.0);
        let before: Option<(f64,)> =
            sqlx::query_as("SELECT mastery FROM mastery_records WHERE user_id = ? AND kp_id = ?")
                .bind(user.id)
                .bind(kp_id)
                .fetch_optional(&mut *tx)
                .await?;
        let before_value = before.map(|(v,)| v).unwrap_or(0.0);
        let row: (f64, i64, f64) = sqlx::query_as(
            "INSERT INTO mastery_records(user_id, kp_id, mastery, attempts, last_score, updated_at) \
             VALUES (?, ?, ?, 1, ?, ?) \
             ON CONFLICT(user_id, kp_id) DO UPDATE SET \
               mastery = ROUND((1.0 - ?) * mastery_records.mastery + ? * excluded.mastery, 4), \
               attempts = mastery_records.attempts + 1, \
               last_score = excluded.last_score, \
               updated_at = excluded.updated_at \
             RETURNING mastery, attempts, last_score",
        )
        .bind(user.id)
        .bind(kp_id)
        .bind(safe_score)
        .bind(safe_score)
        .bind(&now)
        .bind(EMA_ALPHA)
        .bind(EMA_ALPHA)
        .fetch_one(&mut *tx)
        .await?;
        let meta: Option<(String, String)> =
            sqlx::query_as("SELECT code, title FROM knowledge_points WHERE id = ?")
                .bind(kp_id)
                .fetch_optional(&mut *tx)
                .await?;
        let (code, title) = meta.unwrap_or_default();
        kp_meta.insert(*kp_id, (code.clone(), title.clone()));
        mastery_changes.push(json!({
            "kp_id": kp_id,
            "kp_code": code,
            "kp_title": title,
            "before": (before_value * 10000.0).round() / 10000.0,
            "after": row.0,
            "attempts": row.1,
            "last_score": row.2,
        }));
    }

    let score_db = overall.unwrap_or(0.0);
    let attempt_res = sqlx::query(
        "INSERT INTO assessment_attempts(user_id, course_id, kp_id, resource_id, score, total, detail_json, source, created_at) \
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(user.id)
    .bind(course.id)
    .bind(attempt_kp_id)
    .bind(resource_id)
    .bind(score_db)
    .bind(expected_count as f64)
    .bind(&detail_json)
    .bind(source)
    .bind(&now)
    .execute(&mut *tx)
    .await?;
    let attempt_id = attempt_res.last_insert_rowid();

    let affected_wrong_ids =
        record_wrong_attempts(&mut *tx, user.id, resource_id, &details, &item_map, &now).await?;
    tx.commit().await?;

    let finished = now_iso();
    sqlx::query(
        "UPDATE agent_runs SET status = 'completed', elapsed_ms = ?, completed_at = ? WHERE id = ?",
    )
    .bind(started.elapsed().as_millis() as i64)
    .bind(&finished)
    .bind(run_id)
    .execute(&state.db)
    .await?;

    let correct_count = details
        .iter()
        .filter(|d| d.get("correct").and_then(|v| v.as_bool()) == Some(true))
        .count() as i64;
    let weak_knowledge_points: Vec<Value> = mastery_changes
        .iter()
        .filter(|change| change["after"].as_f64().unwrap_or(1.0) < WEAK_THRESHOLD)
        .map(|change| {
            let kp_id = change["kp_id"].as_i64().unwrap_or(0);
            let (code, title) = kp_meta.get(&kp_id).cloned().unwrap_or_default();
            json!({"kp_id": kp_id, "title": format!("{} {}", code, title).trim()})
        })
        .collect();

    Ok(json!({
        "attempt_id": attempt_id,
        "run_id": run_id,
        "score": overall,
        "total": expected_count,
        "correct": correct_count,
        "details": details,
        "mastery": mastery_changes,
        "weak_knowledge_points": weak_knowledge_points,
        "wrong_question_ids": affected_wrong_ids,
        "degraded": false,
        "trace": [],
    }))
}

async fn record_wrong_attempts(
    tx: &mut sqlx::SqliteConnection,
    user_id: i64,
    attempt_resource_id: Option<i64>,
    details: &[Value],
    item_map: &HashMap<i64, QuizItemRow>,
    now: &str,
) -> ApiResult<Vec<i64>> {
    let mut affected: Vec<i64> = Vec::new();
    let mut seen: BTreeSet<i64> = BTreeSet::new();
    for detail in details {
        let Some(item_id) = detail.get("quiz_item_id").and_then(|v| v.as_i64()) else {
            continue;
        };
        if !seen.insert(item_id) {
            continue;
        }
        let Some(item) = item_map.get(&item_id) else {
            continue;
        };
        let Some(item_resource_id) = item.resource_id else {
            continue;
        };
        if let Some(rid) = attempt_resource_id {
            if item_resource_id != rid {
                continue;
            }
        }
        let score_value = detail.get("score").and_then(|v| v.as_f64());
        let correct_value = detail.get("correct").and_then(|v| v.as_bool());
        let (Some(score), Some(correct)) = (score_value, correct_value) else {
            // pending / 未批改：不更新掌握度与错题本
            continue;
        };
        let answer_text = detail
            .get("answer")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let fully_correct = correct && score >= FULL_SCORE_RATIO;
        if !fully_correct {
            let existing: Option<(i64,)> = sqlx::query_as(
                "SELECT id FROM wrong_questions WHERE user_id = ? AND quiz_item_id = ?",
            )
            .bind(user_id)
            .bind(item_id)
            .fetch_optional(&mut *tx)
            .await?;
            let wrong_id = if let Some((id,)) = existing {
                sqlx::query(
                    "UPDATE wrong_questions SET status = 'reviewing', error_count = error_count + 1, \
                     correct_streak = 0, last_wrong_at = ?, last_practiced_at = ?, updated_at = ? WHERE id = ?",
                )
                .bind(now)
                .bind(now)
                .bind(now)
                .bind(id)
                .execute(&mut *tx)
                .await?;
                id
            } else {
                let res = sqlx::query(
                    "INSERT INTO wrong_questions(user_id, quiz_item_id, status, error_count, correct_streak, last_wrong_at, last_practiced_at, created_at, updated_at) \
                     VALUES (?, ?, 'new', 1, 0, ?, ?, ?, ?)",
                )
                .bind(user_id)
                .bind(item_id)
                .bind(now)
                .bind(now)
                .bind(now)
                .bind(now)
                .execute(&mut *tx)
                .await?;
                res.last_insert_rowid()
            };
            sqlx::query(
                "INSERT INTO wrong_question_attempts(wrong_id, user_id, answer, correct, score, created_at) VALUES (?, ?, ?, 0, ?, ?)",
            )
            .bind(wrong_id)
            .bind(user_id)
            .bind(&answer_text)
            .bind(score)
            .bind(now)
            .execute(&mut *tx)
            .await?;
            affected.push(wrong_id);
        } else {
            let existing: Option<(i64, i64)> = sqlx::query_as(
                "SELECT id, correct_streak FROM wrong_questions WHERE user_id = ? AND quiz_item_id = ?",
            )
            .bind(user_id)
            .bind(item_id)
            .fetch_optional(&mut *tx)
            .await?;
            let Some((wrong_id, streak)) = existing else {
                continue;
            };
            let next_streak = streak + 1;
            let status = if next_streak >= 2 {
                "mastered"
            } else {
                "reviewing"
            };
            sqlx::query(
                "UPDATE wrong_questions SET correct_streak = ?, status = ?, last_practiced_at = ?, updated_at = ? WHERE id = ?",
            )
            .bind(next_streak)
            .bind(status)
            .bind(now)
            .bind(now)
            .bind(wrong_id)
            .execute(&mut *tx)
            .await?;
            sqlx::query(
                "INSERT INTO wrong_question_attempts(wrong_id, user_id, answer, correct, score, created_at) VALUES (?, ?, ?, 1, ?, ?)",
            )
            .bind(wrong_id)
            .bind(user_id)
            .bind(&answer_text)
            .bind(score)
            .bind(now)
            .execute(&mut *tx)
            .await?;
            affected.push(wrong_id);
        }
    }
    Ok(affected)
}

fn parse_details(detail_json: &str) -> Vec<Value> {
    serde_json::from_str::<Vec<Value>>(detail_json).unwrap_or_default()
}

fn attempt_metrics(details: &[Value]) -> (Option<f64>, i64, Vec<i64>) {
    let mut graded = 0i64;
    let mut sum = 0.0f64;
    let mut correct = 0i64;
    let mut weak_set: BTreeSet<i64> = BTreeSet::new();
    for detail in details {
        if let Some(score) = detail.get("score").and_then(|v| v.as_f64()) {
            graded += 1;
            sum += score;
            if detail.get("correct").and_then(|v| v.as_bool()) == Some(true) {
                correct += 1;
            }
            if score < WEAK_THRESHOLD {
                if let Some(kp_id) = detail.get("kp_id").and_then(|v| v.as_i64()) {
                    weak_set.insert(kp_id);
                }
            }
        }
    }
    let score = if graded > 0 {
        Some(sum / graded as f64)
    } else {
        None
    };
    (score, correct, weak_set.into_iter().collect())
}

async fn submit_attempt(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<AttemptRequest>,
) -> ApiResult<Json<Value>> {
    let course_uuid = payload.course_uuid.unwrap_or_default().trim().to_string();
    if course_uuid.is_empty() {
        return Err(ApiError::unprocessable("course_uuid 必填"));
    }
    if payload.task_id.is_some() {
        return Err(ApiError::unprocessable(
            "教学任务作答请通过教学任务接口提交",
        ));
    }
    let course = get_course_by_uuid(&state.db, &course_uuid).await?;
    ensure_course_visible(&state.db, &user, &course).await?;
    let answers = payload.answers.unwrap_or_default();
    let allow_unapproved = user.role != "student";
    let result = run_assessment(
        &state,
        &user,
        &course,
        payload.resource_id,
        &answers,
        "assessment",
        allow_unapproved,
    )
    .await?;
    Ok(Json(result))
}

#[derive(Deserialize)]
struct MasteryQuery {
    course_uuid: Option<String>,
}

#[derive(sqlx::FromRow)]
struct MasteryDbRow {
    kp_id: i64,
    kp_code: String,
    kp_title: String,
    mastery: f64,
    attempts: i64,
    last_score: f64,
    updated_at: String,
}

async fn get_mastery(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<MasteryQuery>,
) -> ApiResult<Json<Value>> {
    let course_uuid = params.course_uuid.filter(|v| !v.trim().is_empty());
    let rows = sqlx::query_as::<_, MasteryDbRow>(
        "SELECT m.kp_id, kp.code AS kp_code, kp.title AS kp_title, m.mastery, m.attempts, m.last_score, m.updated_at \
         FROM mastery_records m JOIN knowledge_points kp ON kp.id = m.kp_id \
         JOIN courses c ON c.id = kp.course_id \
         WHERE m.user_id = ? AND (? IS NULL OR c.course_uuid = ?) \
         ORDER BY m.kp_id ASC",
    )
    .bind(user.id)
    .bind(&course_uuid)
    .bind(&course_uuid)
    .fetch_all(&state.db)
    .await?;
    let mastery: Vec<Value> = rows
        .into_iter()
        .map(|row| {
            json!({
                "kp_id": row.kp_id,
                "kp_code": row.kp_code,
                "kp_title": row.kp_title,
                "mastery": row.mastery,
                "attempts": row.attempts,
                "last_score": row.last_score,
                "updated_at": row.updated_at,
                "weak": row.mastery < WEAK_THRESHOLD,
            })
        })
        .collect();
    let weak: Vec<Value> = mastery
        .iter()
        .filter(|row| row["weak"].as_bool() == Some(true))
        .cloned()
        .collect();
    Ok(Json(json!({
        "count": mastery.len(),
        "mastery": mastery,
        "weak_knowledge_points": weak,
    })))
}

#[derive(Deserialize)]
struct AttemptsQuery {
    course_uuid: Option<String>,
    limit: Option<i64>,
}

#[derive(sqlx::FromRow)]
struct AttemptListRow {
    id: i64,
    resource_id: Option<i64>,
    course_uuid: String,
    score: f64,
    total: f64,
    detail_json: String,
    source: String,
    created_at: String,
}

async fn list_attempts(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<AttemptsQuery>,
) -> ApiResult<Json<Value>> {
    let limit = params.limit.unwrap_or(20);
    if !(1..=100).contains(&limit) {
        return Err(ApiError::unprocessable("limit 必须在 1~100 之间"));
    }
    let course_uuid = params.course_uuid.filter(|v| !v.trim().is_empty());
    let rows = sqlx::query_as::<_, AttemptListRow>(
        "SELECT a.id, a.resource_id, c.course_uuid, a.score, a.total, a.detail_json, a.source, a.created_at \
         FROM assessment_attempts a JOIN courses c ON c.id = a.course_id \
         WHERE a.user_id = ? AND (? IS NULL OR c.course_uuid = ?) \
         ORDER BY a.id DESC LIMIT ?",
    )
    .bind(user.id)
    .bind(&course_uuid)
    .bind(&course_uuid)
    .bind(limit)
    .fetch_all(&state.db)
    .await?;
    let mut attempts = Vec::new();
    for row in rows {
        let details = parse_details(&row.detail_json);
        let (_, correct, weak_kp_ids) = attempt_metrics(&details);
        let graded_count = details
            .iter()
            .filter(|d| d.get("score").and_then(|v| v.as_f64()).is_some())
            .count();
        let score = if graded_count > 0 {
            json!(row.score)
        } else {
            Value::Null
        };
        attempts.push(json!({
            "id": row.id,
            "resource_id": row.resource_id,
            "course_uuid": row.course_uuid,
            "score": score,
            "total": row.total,
            "correct": correct,
            "weak_kp_ids": weak_kp_ids,
            "degraded": false,
            "source": row.source,
            "created_at": row.created_at,
        }));
    }
    Ok(Json(json!({"count": attempts.len(), "attempts": attempts})))
}

#[derive(sqlx::FromRow)]
struct AttemptDetailRow {
    id: i64,
    user_id: i64,
    course_id: i64,
    course_uuid: String,
    resource_id: Option<i64>,
    score: f64,
    total: f64,
    detail_json: String,
    source: String,
    created_at: String,
}

async fn get_attempt(
    State(state): State<AppState>,
    user: AuthUser,
    Path(attempt_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let row = sqlx::query_as::<_, AttemptDetailRow>(
        "SELECT a.id, a.user_id, a.course_id, c.course_uuid, a.resource_id, a.score, a.total, a.detail_json, a.source, a.created_at \
         FROM assessment_attempts a JOIN courses c ON c.id = a.course_id WHERE a.id = ?",
    )
    .bind(attempt_id)
    .fetch_optional(&state.db)
    .await?
    .ok_or_else(|| ApiError::not_found("作答记录不存在"))?;
    if row.user_id != user.id && !user.is_admin() {
        let course = sqlx::query_as::<_, Course>(
            "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?",
        )
        .bind(row.course_id)
        .fetch_optional(&state.db)
        .await?;
        let allowed = match &course {
            Some(course) => can_edit_course(&state.db, &user, course).await?,
            None => false,
        };
        if !allowed {
            return Err(ApiError::forbidden("无权查看他人的作答"));
        }
    }
    let mut details = parse_details(&row.detail_json);
    for detail in details.iter_mut() {
        if let Some(item_id) = detail.get("quiz_item_id").and_then(|v| v.as_i64()) {
            if let Some(item) = fetch_quiz_item(&state.db, item_id).await? {
                if let Some(obj) = detail.as_object_mut() {
                    obj.entry("stem".to_string())
                        .or_insert_with(|| json!(item.stem));
                }
            }
        }
    }
    let (_, correct, weak_kp_ids) = attempt_metrics(&details);
    let graded_count = details
        .iter()
        .filter(|d| d.get("score").and_then(|v| v.as_f64()).is_some())
        .count();
    let score = if graded_count > 0 {
        json!(row.score)
    } else {
        Value::Null
    };
    Ok(Json(json!({
        "id": row.id,
        "resource_id": row.resource_id,
        "course_uuid": row.course_uuid,
        "score": score,
        "total": row.total,
        "correct": correct,
        "details": details,
        "weak_kp_ids": weak_kp_ids,
        "degraded": false,
        "source": row.source,
        "created_at": row.created_at,
    })))
}
