use std::convert::Infallible;
use std::pin::Pin;
use std::time::Instant;

use axum::extract::State;
use axum::response::sse::{Event, Sse};
use axum::routing::post;
use axum::{Json, Router};
use futures_util::Stream;
use serde::Deserialize;
use serde_json::{json, Map, Value};
use sqlx::FromRow;
use tokio::sync::mpsc;

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::courses::{ensure_course_editor, get_course_by_uuid, Course};
use crate::db::now_iso;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::infra::llm::{record_usage, ChatMessage, LlmResponse};
use crate::infra::sse::json_event;
use crate::knowledge::{prepare_evidence, Citation, RetrievalScope};
use crate::resources::content::{fetch_resource, resource_payload};

const RESOURCE_TYPES: [&str; 5] = ["doc", "mindmap", "quiz", "reading", "animation"];

type SseStream = Pin<Box<dyn Stream<Item = Result<Event, Infallible>> + Send>>;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/resources/generate", post(generate_resource))
        .route("/resources/generate/stream", post(generate_resource_stream))
}

#[derive(Deserialize)]
struct GenerateRequest {
    course_uuid: Option<String>,
    kp_id: Option<i64>,
    resource_type: Option<String>,
    #[serde(default)]
    profile_hint: String,
}

#[derive(Debug, Clone, FromRow)]
struct PointRow {
    id: i64,
    course_id: i64,
    code: String,
    title: String,
}

fn type_label(resource_type: &str) -> &'static str {
    match resource_type {
        "doc" => "图文讲义",
        "mindmap" => "思维导图",
        "quiz" => "测验题",
        "reading" => "拓展阅读清单",
        "animation" => "教学动画脚本",
        _ => "学习资源",
    }
}

fn resource_schema(resource_type: &str) -> &'static str {
    match resource_type {
        "doc" => "{\"title\": \"标题\", \"summary\": \"一段摘要\", \"sections\": [{\"heading\": \"小节标题\", \"body\": \"小节正文（可含要点列表）\"}]}",
        "mindmap" => "{\"title\": \"根节点\", \"children\": [{\"title\": \"一级节点\", \"note\": \"可选说明\", \"children\": [{\"title\": \"二级节点\", \"children\": []}]}]}",
        "quiz" => "{\"title\": \"测验标题\", \"instructions\": \"作答说明\", \"questions\": [{\"stem\": \"题干\", \"question_type\": \"single_choice|multi_choice|true_false|short_answer\", \"options\": [\"A\", \"B\", \"C\", \"D\"], \"answer\": \"正确答案\", \"explanation\": \"解析（必须引用资料依据）\", \"difficulty\": \"easy|medium|hard\", \"rubric\": [\"主观题评分要点\"]}]}",
        "reading" => "{\"title\": \"阅读清单标题\", \"items\": [{\"title\": \"材料标题\", \"url\": \"可选链接\", \"why\": \"推荐理由\", \"source\": \"来源（必须是参考资料中的出处）\"}]}",
        "animation" => "{\"title\": \"动画标题\", \"scenes\": [{\"title\": \"场景标题\", \"description\": \"画面描述\", \"duration_seconds\": 8, \"narration\": \"旁白\"}]}",
        _ => "{}",
    }
}

fn build_prompt(
    point: &PointRow,
    resource_type: &str,
    context: &str,
    profile_hint: &str,
) -> Vec<ChatMessage> {
    let label = type_label(resource_type);
    let system = format!(
        "你是一名严谨、专业的工程教育教学设计师，具备机械工程及相关工程技术领域的专业知识和教学设计能力，面向机械类及相关专业的学习者设计高质量学习资源。你的工作范围涵盖机械基础、机械设计、机械制造、材料科学与成型、模具技术、汽车工程、机械控制及机器人技术等相关领域，应根据当前知识点所属领域和具体教学需求组织内容，不局限于某一门课程。\n必须遵守以下要求：\n1. 知识依据：严格以【参考资料】为事实依据，不得编造或引入参考资料之外的知识点、公式、参数、技术标准、实验数据和结论。\n2. 内容准确：所有事实性结论必须能够从参考资料中找到依据，保持专业术语、技术原理、公式和数据的准确性。\n3. 教学设计：根据资源类型和知识点特点组织内容，突出核心知识、内在逻辑和必要的工程应用，兼顾专业严谨性与可读性。\n4. 个性化设计：结合学习者画像调整内容难度、讲解深度和表达方式，但不得因此改变专业知识的准确性。\n5. 信息不足：参考资料无法支撑的内容不得自行推断或补充，应在 JSON 结构允许的范围内如实处理。\n6. 输出格式：只输出一个符合指定结构的 JSON 对象，不得输出 Markdown 代码块、前后说明或其他无关文字。\n目标资源类型：{label}\nJSON 结构：{}",
        resource_schema(resource_type)
    );
    let hint = if profile_hint.trim().is_empty() {
        "（未提供画像）"
    } else {
        profile_hint.trim()
    };
    let user = format!(
        "【知识点】{} {}\n【学习者画像】\n{}\n\n【参考资料】\n{}\n\n请围绕当前知识点生成一份{}。内容应紧扣知识点，准确提炼参考资料中的核心知识，根据资源类型合理组织结构，并充分考虑学习者的知识基础和学习需求。确保内容具有明确的教学价值、完整的逻辑结构和准确的专业表达，严格遵循指定 JSON 结构输出。",
        point.code, point.title, hint, context, label
    );
    vec![
        ChatMessage {
            role: "system".into(),
            content: system,
        },
        ChatMessage {
            role: "user".into(),
            content: user,
        },
    ]
}

fn extract_json_object(text: &str) -> Result<Value, String> {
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

fn as_string_field(value: Option<&Value>) -> String {
    match value {
        Some(Value::String(s)) => s.trim().to_string(),
        Some(Value::Null) | None => String::new(),
        Some(other) => other.to_string(),
    }
}

fn as_string_list(value: Option<&Value>) -> Result<Vec<String>, String> {
    match value {
        Some(Value::Array(items)) => Ok(items
            .iter()
            .map(|v| match v {
                Value::String(s) => s.trim().to_string(),
                Value::Null => String::new(),
                other => other.to_string(),
            })
            .filter(|s| !s.is_empty())
            .collect()),
        Some(Value::String(s)) => Ok(vec![s.trim().to_string()]
            .into_iter()
            .filter(|s| !s.is_empty())
            .collect()),
        Some(Value::Null) | None => Ok(Vec::new()),
        Some(_) => Err("字段必须是字符串数组".to_string()),
    }
}

fn normalize_mindmap_nodes(
    value: Option<&Value>,
    depth: usize,
) -> Result<(Vec<Value>, usize), String> {
    if depth > 5 {
        return Err("思维导图层级超过 5 层".to_string());
    }
    let nodes = match value {
        Some(Value::Array(items)) => items,
        Some(Value::Null) | None => return Ok((Vec::new(), 0)),
        Some(_) => return Err("思维导图 children 必须是数组".to_string()),
    };
    let mut out = Vec::new();
    let mut total = 0usize;
    for node in nodes {
        let Some(obj) = node.as_object() else {
            return Err("思维导图节点必须是对象".to_string());
        };
        let title = as_string_field(obj.get("title"));
        if title.is_empty() {
            return Err("思维导图存在空标题节点".to_string());
        }
        let note = as_string_field(obj.get("note"));
        let (children, child_count) = normalize_mindmap_nodes(obj.get("children"), depth + 1)?;
        total += 1 + child_count;
        out.push(json!({"title": title, "note": note, "children": children}));
    }
    Ok((out, total))
}

/// Collect every string value nested in the generated JSON payload so inline
/// citation markers such as `[E1]` can be validated against the evidence set.
fn collect_strings(value: &Value, out: &mut Vec<String>) {
    match value {
        Value::String(text) => {
            if !text.trim().is_empty() {
                out.push(text.clone());
            }
        }
        Value::Array(items) => {
            for item in items {
                collect_strings(item, out);
            }
        }
        Value::Object(map) => {
            for item in map.values() {
                collect_strings(item, out);
            }
        }
        _ => {}
    }
}

/// Validate that citation markers in generated text all reference evidence ids
/// from this generation's evidence pack. Returns the list of problems.
pub(crate) fn validate_resource_citations(content: &Value, citations: &[Citation]) -> Vec<String> {
    let allowed: Vec<String> = citations
        .iter()
        .map(|c| c.evidence_id.clone())
        .filter(|id| !id.trim().is_empty())
        .collect();
    let mut texts = Vec::new();
    collect_strings(content, &mut texts);
    validate_citation_texts(&texts, &[], &allowed)
}

/// Validate a list of text snippets (and a second source, e.g. quiz item
/// explanations stored outside content_json) against allowed evidence ids.
pub(crate) fn validate_citation_texts(
    texts: &[String],
    extra: &[String],
    allowed: &[String],
) -> Vec<String> {
    let mut errors = Vec::new();
    for text in texts.iter().chain(extra.iter()) {
        for err in crate::knowledge::evidence::validate_citation_text(text, allowed.iter()) {
            if !errors.contains(&err) {
                errors.push(err);
            }
        }
    }
    errors
}

fn validate_resource(resource_type: &str, payload: &Value) -> Result<Value, String> {
    let Some(obj) = payload.as_object() else {
        return Err("资源内容必须是 JSON 对象".to_string());
    };
    match resource_type {
        "doc" => {
            let title = as_string_field(obj.get("title"));
            let summary = as_string_field(obj.get("summary"));
            let raw_sections = obj
                .get("sections")
                .and_then(|v| v.as_array())
                .ok_or_else(|| "doc 必须包含 sections 数组".to_string())?;
            if raw_sections.is_empty() {
                return Err("doc 必须包含 sections 数组".to_string());
            }
            let mut sections = Vec::new();
            for section in raw_sections {
                let Some(sec) = section.as_object() else {
                    return Err("doc 的 section 必须是对象".to_string());
                };
                let heading = as_string_field(sec.get("heading"));
                let body = as_string_field(sec.get("body"));
                sections.push(json!({"heading": heading, "body": body}));
            }
            let has_body = sections.iter().any(|s| {
                s["body"]
                    .as_str()
                    .map(|v| !v.trim().is_empty())
                    .unwrap_or(false)
            });
            if !has_body {
                return Err("doc 的 sections 全部为空".to_string());
            }
            Ok(json!({"title": title, "summary": summary, "sections": sections}))
        }
        "mindmap" => {
            let title = as_string_field(obj.get("title"));
            if title.is_empty() {
                return Err("mindmap 缺少根节点标题".to_string());
            }
            let raw_children = obj
                .get("children")
                .and_then(|v| v.as_array())
                .ok_or_else(|| "mindmap 必须包含 children 数组".to_string())?;
            if raw_children.is_empty() {
                return Err("mindmap 必须包含 children 数组".to_string());
            }
            let (children, total) = normalize_mindmap_nodes(obj.get("children"), 1)?;
            if total == 0 {
                return Err("mindmap 没有任何子节点".to_string());
            }
            Ok(json!({"title": title, "children": children}))
        }
        "quiz" => {
            let title = as_string_field(obj.get("title"));
            let instructions = as_string_field(obj.get("instructions"));
            let raw_questions = obj
                .get("questions")
                .and_then(|v| v.as_array())
                .ok_or_else(|| "quiz 必须包含 questions 数组".to_string())?;
            if raw_questions.len() < 3 {
                return Err(format!(
                    "quiz 至少需要 3 题，当前 {} 题",
                    raw_questions.len()
                ));
            }
            let mut questions = Vec::new();
            for (index, question) in raw_questions.iter().enumerate() {
                let number = index + 1;
                let Some(q) = question.as_object() else {
                    return Err(format!("第 {number} 题必须是对象"));
                };
                let stem = as_string_field(q.get("stem"));
                if stem.is_empty() {
                    return Err(format!("第 {number} 题缺少题干"));
                }
                let answer = as_string_field(q.get("answer"));
                if answer.is_empty() {
                    return Err(format!("第 {number} 题缺少答案"));
                }
                let explanation = as_string_field(q.get("explanation"));
                if explanation.is_empty() {
                    return Err(format!("第 {number} 题缺少解析"));
                }
                let raw_type = as_string_field(q.get("question_type")).to_lowercase();
                let question_type = match raw_type.as_str() {
                    "single" | "choice" | "single_choice" => "single_choice",
                    "multi" | "multiple_choice" | "multi_choice" => "multi_choice",
                    "judge" | "boolean" | "true_false" => "true_false",
                    "short" | "essay" | "short_answer" => "short_answer",
                    _ => "single_choice",
                };
                let options = as_string_list(q.get("options"))?;
                if matches!(question_type, "single_choice" | "multi_choice") && options.len() < 2 {
                    return Err(format!("第 {number} 题选项少于 2 个"));
                }
                let rubric = as_string_list(q.get("rubric"))?;
                let difficulty = {
                    let d = as_string_field(q.get("difficulty"));
                    if d.is_empty() {
                        "medium".to_string()
                    } else {
                        d
                    }
                };
                questions.push(json!({
                    "stem": stem,
                    "question_type": question_type,
                    "options": options,
                    "answer": answer,
                    "explanation": explanation,
                    "difficulty": difficulty,
                    "rubric": rubric,
                }));
            }
            Ok(json!({"title": title, "instructions": instructions, "questions": questions}))
        }
        "reading" => {
            let title = as_string_field(obj.get("title"));
            let raw_items = obj
                .get("items")
                .and_then(|v| v.as_array())
                .ok_or_else(|| "reading 必须包含 items 数组".to_string())?;
            if raw_items.len() < 2 {
                return Err("reading 至少需要 2 条阅读材料".to_string());
            }
            let mut items = Vec::new();
            for item in raw_items {
                let Some(it) = item.as_object() else {
                    return Err("reading 条目必须是对象".to_string());
                };
                items.push(json!({
                    "title": as_string_field(it.get("title")),
                    "url": as_string_field(it.get("url")),
                    "why": as_string_field(it.get("why")),
                    "source": as_string_field(it.get("source")),
                }));
            }
            let valid = items.iter().any(|it| {
                let title = it["title"].as_str().unwrap_or("");
                let why = it["why"].as_str().unwrap_or("");
                let source = it["source"].as_str().unwrap_or("");
                !title.is_empty() && (!why.is_empty() || !source.is_empty())
            });
            if !valid {
                return Err("reading 条目缺少标题或推荐理由/来源".to_string());
            }
            Ok(json!({"title": title, "items": items}))
        }
        "animation" => {
            let title = as_string_field(obj.get("title"));
            let raw_scenes = obj
                .get("scenes")
                .and_then(|v| v.as_array())
                .ok_or_else(|| "animation 必须包含 scenes 数组".to_string())?;
            if raw_scenes.len() < 2 {
                return Err("animation 至少需要 2 个场景".to_string());
            }
            let mut scenes = Vec::new();
            for scene in raw_scenes {
                let Some(sc) = scene.as_object() else {
                    return Err("animation 场景必须是对象".to_string());
                };
                let duration = sc
                    .get("duration_seconds")
                    .and_then(|v| {
                        v.as_i64()
                            .or_else(|| v.as_f64().map(|f| f as i64))
                            .or_else(|| v.as_str().and_then(|s| s.trim().parse::<i64>().ok()))
                    })
                    .unwrap_or(5)
                    .clamp(1, 120);
                scenes.push(json!({
                    "title": as_string_field(sc.get("title")),
                    "description": as_string_field(sc.get("description")),
                    "duration_seconds": duration,
                    "narration": as_string_field(sc.get("narration")),
                }));
            }
            let has_description = scenes.iter().any(|s| {
                s["description"]
                    .as_str()
                    .map(|v| !v.trim().is_empty())
                    .unwrap_or(false)
            });
            if !has_description {
                return Err("animation 场景缺少描述".to_string());
            }
            Ok(json!({"title": title, "scenes": scenes}))
        }
        _ => Err(format!("不支持的资源类型：{resource_type}")),
    }
}

struct Emitter {
    tx: Option<mpsc::Sender<Event>>,
    trace: Vec<Value>,
    started: Instant,
}

impl Emitter {
    fn new(tx: Option<mpsc::Sender<Event>>, started: Instant) -> Self {
        Self {
            tx,
            trace: Vec::new(),
            started,
        }
    }

    async fn emit(
        &mut self,
        event_type: &str,
        summary: String,
        data: Option<Value>,
    ) -> Result<(), ()> {
        let elapsed_ms = self.started.elapsed().as_millis() as i64;
        let mut event = json!({
            "type": event_type,
            "agent_type": "resource",
            "summary": summary,
            "elapsed_ms": elapsed_ms,
        });
        if let Some(data) = data {
            if let Some(obj) = event.as_object_mut() {
                obj.insert("data".into(), data);
            }
        }
        self.trace.push(event.clone());
        if let Some(tx) = &self.tx {
            if tx.send(json_event("trace", &event)).await.is_err() {
                return Err(());
            }
        }
        Ok(())
    }

    async fn send_event(&self, event: &str, data: &Value) -> Result<(), ()> {
        if let Some(tx) = &self.tx {
            if tx.send(json_event(event, data)).await.is_err() {
                return Err(());
            }
        }
        Ok(())
    }
}

enum CoreOutcome {
    Done {
        resource: Value,
        citations: Vec<Citation>,
        evidence_status: String,
        has_evidence: bool,
        evidence_report: Value,
        run_id: i64,
        trace: Vec<Value>,
    },
    Refused {
        reason: String,
        evidence_status: String,
        evidence_report: Value,
        run_id: i64,
        trace: Vec<Value>,
    },
    Failed {
        error: ApiError,
        run_id: i64,
    },
    Cancelled,
}

async fn call_complete(
    state: &AppState,
    messages: Vec<ChatMessage>,
    tx: Option<&mpsc::Sender<Event>>,
) -> Result<Result<LlmResponse, ApiError>, ()> {
    if let Some(tx) = tx {
        tokio::select! {
            biased;
            _ = tx.closed() => Err(()),
            res = state.llm.complete(&state.db, &messages, None) => Ok(res),
        }
    } else {
        Ok(state.llm.complete(&state.db, &messages, None).await)
    }
}

async fn generate_core(
    state: &AppState,
    user_id: i64,
    course: &Course,
    point: &PointRow,
    resource_type: &str,
    profile_hint: &str,
    run_id: i64,
    emitter: &mut Emitter,
) -> ApiResult<CoreOutcome> {
    if emitter
        .emit("agent_start", "resource 开始执行".to_string(), None)
        .await
        .is_err()
    {
        return Ok(CoreOutcome::Cancelled);
    }
    let query = point.title.trim().to_string();
    let scope = RetrievalScope::for_points(course.course_uuid.clone(), vec![point.id]);
    let search_result = state.knowledge.search(&state.db, &scope, &query, 6).await;
    let (candidate_count, evidence) = match search_result {
        Ok(sr) => {
            let count = sr.candidates.len();
            let pkg = prepare_evidence(
                &state.db,
                &state.llm,
                user_id,
                &query,
                Some(&sr),
                None,
                false,
            )
            .await;
            (count, pkg)
        }
        Err(err) => {
            let pkg = prepare_evidence(
                &state.db,
                &state.llm,
                user_id,
                &query,
                None,
                Some(&err.message),
                false,
            )
            .await;
            (0, pkg)
        }
    };
    let citations = evidence.citations.clone();
    let summary = format!(
        "检索到 {} 条资料，可引用 {} 条，证据状态 {}",
        candidate_count,
        citations.len(),
        evidence.status
    );
    if emitter
        .emit(
            "retrieval",
            summary,
            Some(json!({
                "candidates": candidate_count,
                "citations": citations.len(),
                "evidence_status": evidence.status,
            })),
        )
        .await
        .is_err()
    {
        return Ok(CoreOutcome::Cancelled);
    }
    let usable = evidence.usable && !citations.is_empty() && evidence.status != "INSUFFICIENT";
    if !usable {
        if emitter
            .emit(
                "refusal",
                "知识库中没有足够依据，拒绝生成资源".to_string(),
                Some(json!({"evidence_status": evidence.status})),
            )
            .await
            .is_err()
        {
            return Ok(CoreOutcome::Cancelled);
        }
        return Ok(CoreOutcome::Refused {
            reason: "知识库中没有与该知识点相关的可引用资料，请先上传资料并建立索引".to_string(),
            evidence_status: evidence.status,
            evidence_report: evidence.report,
            run_id,
            trace: emitter.trace.clone(),
        });
    }
    let context = if !evidence.context.trim().is_empty() {
        evidence.context.clone()
    } else {
        citations
            .iter()
            .map(|c| format!("【{}】{}\n{}", c.index, c.title, c.excerpt))
            .collect::<Vec<_>>()
            .join("\n\n")
    };
    let messages = build_prompt(point, resource_type, &context, profile_hint);
    if emitter
        .emit(
            "llm_call",
            format!("生成{}", type_label(resource_type)),
            Some(json!({"run_id": run_id})),
        )
        .await
        .is_err()
    {
        return Ok(CoreOutcome::Cancelled);
    }
    let llm_result = match call_complete(state, messages, emitter.tx.as_ref()).await {
        Ok(res) => res,
        Err(()) => return Ok(CoreOutcome::Cancelled),
    };
    let resp = match llm_result {
        Ok(resp) => resp,
        Err(err) => return Ok(CoreOutcome::Failed { error: err, run_id }),
    };
    record_usage(
        &state.db,
        user_id,
        Some(run_id),
        Some(resp.provider_id),
        &resp.model,
        &resp.usage,
    )
    .await;
    if emitter
        .send_event("delta", &json!({"text": resp.content}))
        .await
        .is_err()
    {
        return Ok(CoreOutcome::Cancelled);
    }
    let parsed = match extract_json_object(&resp.content) {
        Ok(value) => value,
        Err(reason) => {
            let _ = emitter
                .emit(
                    "validation",
                    format!("结构校验失败：{reason}"),
                    Some(json!({"error": reason})),
                )
                .await;
            return Ok(CoreOutcome::Failed {
                error: ApiError::unprocessable(format!("资源结构校验失败：{reason}")),
                run_id,
            });
        }
    };
    let content = match validate_resource(resource_type, &parsed) {
        Ok(content) => content,
        Err(reason) => {
            let _ = emitter
                .emit(
                    "validation",
                    format!("结构校验失败：{reason}"),
                    Some(json!({"error": reason})),
                )
                .await;
            return Ok(CoreOutcome::Failed {
                error: ApiError::unprocessable(format!("资源结构校验失败：{reason}")),
                run_id,
            });
        }
    };
    let citation_errors = validate_resource_citations(&content, &citations);
    if !citation_errors.is_empty() {
        let reason = citation_errors.join("；");
        let _ = emitter
            .emit(
                "validation",
                format!("引用校验失败：{reason}"),
                Some(json!({"error": reason})),
            )
            .await;
        return Ok(CoreOutcome::Failed {
            error: ApiError::unprocessable(format!("资源引用校验失败：{reason}")),
            run_id,
        });
    }
    if emitter
        .emit(
            "validation",
            "资源结构校验通过".to_string(),
            Some(json!({"resource_type": resource_type})),
        )
        .await
        .is_err()
    {
        return Ok(CoreOutcome::Cancelled);
    }

    let content_title = content
        .get("title")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    let title: String = if content_title.is_empty() {
        format!("{}·{}", point.title, type_label(resource_type))
    } else {
        content_title.chars().take(500).collect()
    };
    let citations_json = serde_json::to_string(&citations).unwrap_or_else(|_| "[]".into());
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    let content_json = if resource_type == "quiz" {
        "{}".to_string()
    } else {
        let mut base: Map<String, Value> = content.as_object().cloned().unwrap_or_default();
        base.entry("notice".to_string())
            .or_insert_with(|| json!(""));
        base.insert("evidence_status".into(), json!(evidence.status.clone()));
        base.insert("evidence_ids".into(), json!(evidence.evidence_ids.clone()));
        serde_json::to_string(&Value::Object(base)).unwrap_or_else(|_| "{}".into())
    };
    let res = sqlx::query(
        "INSERT INTO resources(course_id, kp_id, owner_user_id, resource_type, title, content_json, citations_json, status, degraded, validation_error, reviewed_by, review_note, reviewed_at, agent_run_id, created_at, updated_at) \
         VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', 0, NULL, NULL, NULL, NULL, ?, ?, ?)",
    )
    .bind(course.id)
    .bind(point.id)
    .bind(user_id)
    .bind(resource_type)
    .bind(&title)
    .bind(&content_json)
    .bind(&citations_json)
    .bind(run_id)
    .bind(&now)
    .bind(&now)
    .execute(&mut *tx)
    .await?;
    let resource_id = res.last_insert_rowid();
    if resource_type == "quiz" {
        let questions = content
            .get("questions")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        let mut question_ids: Vec<i64> = Vec::new();
        for question in questions {
            let question_type = question["question_type"]
                .as_str()
                .unwrap_or("single_choice");
            let stem = question["stem"].as_str().unwrap_or("");
            let options_json =
                serde_json::to_string(&question["options"]).unwrap_or_else(|_| "[]".into());
            let answer = question["answer"].as_str().unwrap_or("");
            let explanation = question["explanation"].as_str().unwrap_or("");
            let difficulty = question["difficulty"].as_str().unwrap_or("medium");
            let item_res = sqlx::query(
                "INSERT INTO quiz_items(course_id, kp_id, resource_id, question_type, stem, options_json, answer, explanation, difficulty, created_at, updated_at) \
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            )
            .bind(course.id)
            .bind(point.id)
            .bind(resource_id)
            .bind(question_type)
            .bind(stem)
            .bind(&options_json)
            .bind(answer)
            .bind(explanation)
            .bind(difficulty)
            .bind(&now)
            .bind(&now)
            .execute(&mut *tx)
            .await?;
            question_ids.push(item_res.last_insert_rowid());
        }
        let quiz_content = json!({
            "title": title,
            "instructions": content.get("instructions").and_then(|v| v.as_str()).unwrap_or(""),
            "question_ids": question_ids,
            "notice": "",
            "evidence_status": evidence.status.clone(),
            "evidence_ids": evidence.evidence_ids.clone(),
        });
        let quiz_json = serde_json::to_string(&quiz_content).unwrap_or_else(|_| "{}".into());
        sqlx::query("UPDATE resources SET content_json = ? WHERE id = ?")
            .bind(&quiz_json)
            .bind(resource_id)
            .execute(&mut *tx)
            .await?;
    }
    tx.commit().await?;

    let row = fetch_resource(&state.db, resource_id)
        .await?
        .ok_or_else(|| ApiError::internal("资源写入后读取失败"))?;
    let resource = resource_payload(&state.db, &row, &course.course_uuid, false).await?;
    let _ = emitter
        .emit(
            "agent_end",
            "资源生成完成".to_string(),
            Some(json!({"resource_id": resource_id})),
        )
        .await;
    Ok(CoreOutcome::Done {
        resource,
        citations,
        evidence_status: evidence.status,
        has_evidence: true,
        evidence_report: evidence.report,
        run_id,
        trace: emitter.trace.clone(),
    })
}

struct ValidatedGenerate {
    course: Course,
    point: PointRow,
    resource_type: String,
    profile_hint: String,
}

async fn validate_generate(
    state: &AppState,
    user: &AuthUser,
    payload: GenerateRequest,
) -> ApiResult<ValidatedGenerate> {
    let course_uuid = payload.course_uuid.unwrap_or_default().trim().to_string();
    if course_uuid.is_empty() {
        return Err(ApiError::unprocessable("course_uuid 必填"));
    }
    let kp_id = payload
        .kp_id
        .ok_or_else(|| ApiError::unprocessable("kp_id 必填"))?;
    let resource_type = payload.resource_type.unwrap_or_default();
    if !RESOURCE_TYPES.contains(&resource_type.as_str()) {
        return Err(ApiError::unprocessable(
            "resource_type 必须是 doc, mindmap, quiz, reading, animation 之一",
        ));
    }
    if payload.profile_hint.chars().count() > 2000 {
        return Err(ApiError::unprocessable("profile_hint 最多 2000 字"));
    }
    let course = get_course_by_uuid(&state.db, &course_uuid).await?;
    let course = ensure_course_editor(&state.db, user, &course.course_uuid).await?;
    let point = sqlx::query_as::<_, PointRow>(
        "SELECT id, course_id, code, title FROM knowledge_points WHERE id = ?",
    )
    .bind(kp_id)
    .fetch_optional(&state.db)
    .await?
    .ok_or_else(|| ApiError::not_found("知识点不存在"))?;
    if point.course_id != course.id {
        return Err(ApiError::unprocessable("知识点不属于该课程"));
    }
    Ok(ValidatedGenerate {
        course,
        point,
        resource_type,
        profile_hint: payload.profile_hint,
    })
}

async fn create_run(
    state: &AppState,
    user_id: i64,
    point_id: i64,
    resource_type: &str,
) -> ApiResult<i64> {
    let now = now_iso();
    let question = format!("kp_id={point_id}, resource_type={resource_type}");
    let res = sqlx::query(
        "INSERT INTO agent_runs(user_id, run_type, status, question, created_at) VALUES (?, 'resource', 'running', ?, ?)",
    )
    .bind(user_id)
    .bind(&question)
    .bind(&now)
    .execute(&state.db)
    .await?;
    Ok(res.last_insert_rowid())
}

async fn mark_run_completed(
    state: &AppState,
    run_id: i64,
    title: &str,
    citations: &[Citation],
    elapsed_ms: i64,
) {
    let now = now_iso();
    let citations_json = serde_json::to_string(citations).unwrap_or_else(|_| "[]".into());
    let _ = sqlx::query(
        "UPDATE agent_runs SET status = 'completed', answer = ?, citations_json = ?, error = '', elapsed_ms = ?, completed_at = ? \
         WHERE id = ? AND status = 'running'",
    )
    .bind(title)
    .bind(&citations_json)
    .bind(elapsed_ms)
    .bind(&now)
    .bind(run_id)
    .execute(&state.db)
    .await;
}

async fn mark_run_refused(state: &AppState, run_id: i64, reason: &str, elapsed_ms: i64) {
    let now = now_iso();
    let _ = sqlx::query(
        "UPDATE agent_runs SET status = 'refused', error = ?, elapsed_ms = ?, completed_at = ? WHERE id = ? AND status = 'running'",
    )
    .bind(reason)
    .bind(elapsed_ms)
    .bind(&now)
    .bind(run_id)
    .execute(&state.db)
    .await;
}

async fn mark_run_error(state: &AppState, run_id: i64, error: &str, elapsed_ms: i64) {
    let now = now_iso();
    let text: String = error.chars().take(900).collect();
    let _ = sqlx::query(
        "UPDATE agent_runs SET status = 'error', error = ?, elapsed_ms = ?, completed_at = ? WHERE id = ? AND status = 'running'",
    )
    .bind(&text)
    .bind(elapsed_ms)
    .bind(&now)
    .bind(run_id)
    .execute(&state.db)
    .await;
}

async fn mark_run_cancelled(state: &AppState, run_id: i64, elapsed_ms: i64) {
    let now = now_iso();
    let _ = sqlx::query(
        "UPDATE agent_runs SET status = 'cancelled', error = '客户端断开连接', elapsed_ms = ?, completed_at = ? WHERE id = ? AND status = 'running'",
    )
    .bind(elapsed_ms)
    .bind(&now)
    .bind(run_id)
    .execute(&state.db)
    .await;
}

async fn generate_resource(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<GenerateRequest>,
) -> ApiResult<Json<Value>> {
    let input = validate_generate(&state, &user, payload).await?;
    let started = Instant::now();
    let run_id = create_run(&state, user.id, input.point.id, &input.resource_type).await?;
    let mut emitter = Emitter::new(None, started);
    let outcome = generate_core(
        &state,
        user.id,
        &input.course,
        &input.point,
        &input.resource_type,
        &input.profile_hint,
        run_id,
        &mut emitter,
    )
    .await;
    let elapsed_ms = started.elapsed().as_millis() as i64;
    match outcome {
        Ok(CoreOutcome::Done {
            resource,
            citations,
            evidence_status,
            has_evidence,
            evidence_report,
            run_id,
            trace,
        }) => {
            let title = resource.get("title").and_then(|v| v.as_str()).unwrap_or("");
            mark_run_completed(&state, run_id, title, &citations, elapsed_ms).await;
            Ok(Json(json!({
                "resource": resource,
                "refused": false,
                "degraded": false,
                "citations": citations,
                "evidence_status": evidence_status,
                "has_evidence": has_evidence,
                "evidence_report": evidence_report,
                "run_id": run_id,
                "trace": trace,
            })))
        }
        Ok(CoreOutcome::Refused {
            reason,
            evidence_status,
            evidence_report,
            run_id,
            trace,
        }) => {
            mark_run_refused(&state, run_id, &reason, elapsed_ms).await;
            Ok(Json(json!({
                "refused": true,
                "reason": reason,
                "degraded": false,
                "citations": [],
                "evidence_status": evidence_status,
                "evidence_report": evidence_report,
                "run_id": run_id,
                "trace": trace,
            })))
        }
        Ok(CoreOutcome::Failed { error, run_id }) => {
            mark_run_error(&state, run_id, &error.message, elapsed_ms).await;
            Err(error)
        }
        Ok(CoreOutcome::Cancelled) => {
            mark_run_cancelled(&state, run_id, elapsed_ms).await;
            Err(ApiError::service_unavailable("请求已取消"))
        }
        Err(err) => {
            mark_run_error(&state, run_id, &err.message, elapsed_ms).await;
            Err(err)
        }
    }
}

async fn generate_resource_stream(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<GenerateRequest>,
) -> ApiResult<Sse<SseStream>> {
    let input = validate_generate(&state, &user, payload).await?;
    let started = Instant::now();
    let run_id = create_run(&state, user.id, input.point.id, &input.resource_type).await?;
    let (tx, rx) = mpsc::channel::<Event>(16);
    let producer_state = state.clone();
    let user_id = user.id;
    tokio::spawn(async move {
        let meta_ok = tx
            .send(json_event("meta", &json!({"run_id": run_id})))
            .await
            .is_ok();
        if !meta_ok {
            mark_run_cancelled(
                &producer_state,
                run_id,
                started.elapsed().as_millis() as i64,
            )
            .await;
            return;
        }
        let mut emitter = Emitter::new(Some(tx.clone()), started);
        let outcome = generate_core(
            &producer_state,
            user_id,
            &input.course,
            &input.point,
            &input.resource_type,
            &input.profile_hint,
            run_id,
            &mut emitter,
        )
        .await;
        let elapsed_ms = started.elapsed().as_millis() as i64;
        match outcome {
            Ok(CoreOutcome::Done {
                resource,
                citations,
                evidence_status,
                has_evidence,
                run_id,
                ..
            }) => {
                let title = resource.get("title").and_then(|v| v.as_str()).unwrap_or("");
                mark_run_completed(&producer_state, run_id, title, &citations, elapsed_ms).await;
                let _ = tx
                    .send(json_event(
                        "done",
                        &json!({
                            "resource": resource,
                            "citations": citations,
                            "evidence_status": evidence_status,
                            "has_evidence": has_evidence,
                            "run_id": run_id,
                        }),
                    ))
                    .await;
            }
            Ok(CoreOutcome::Refused {
                reason,
                evidence_status,
                run_id,
                ..
            }) => {
                mark_run_refused(&producer_state, run_id, &reason, elapsed_ms).await;
                let _ = tx
                    .send(json_event(
                        "refused",
                        &json!({
                            "refused": true,
                            "reason": reason,
                            "run_id": run_id,
                            "evidence_status": evidence_status,
                        }),
                    ))
                    .await;
            }
            Ok(CoreOutcome::Failed { error, run_id }) => {
                mark_run_error(&producer_state, run_id, &error.message, elapsed_ms).await;
                let _ = tx
                    .send(json_event(
                        "error",
                        &json!({"code": error.code, "message": error.message, "run_id": run_id}),
                    ))
                    .await;
            }
            Ok(CoreOutcome::Cancelled) => {
                mark_run_cancelled(&producer_state, run_id, elapsed_ms).await;
            }
            Err(err) => {
                mark_run_error(&producer_state, run_id, &err.message, elapsed_ms).await;
                let _ = tx
                    .send(json_event(
                        "error",
                        &json!({"code": err.code, "message": err.message, "run_id": run_id}),
                    ))
                    .await;
            }
        }
    });
    let stream = async_stream::stream! {
        let mut rx = rx;
        while let Some(ev) = rx.recv().await {
            yield Ok::<Event, Infallible>(ev);
        }
    };
    Ok(Sse::new(Box::pin(stream)))
}
