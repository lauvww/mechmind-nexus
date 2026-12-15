use std::collections::HashSet;
use std::convert::Infallible;
use std::pin::Pin;
use std::time::Instant;

use axum::extract::{Query, State};
use axum::response::sse::{Event, Sse};
use axum::routing::{get, post};
use axum::{Json, Router};
use futures_util::Stream;
use serde::Deserialize;
use serde_json::{json, Value};
use tokio::sync::mpsc;

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::courses::{ensure_course_visible, get_course_by_uuid};
use crate::db::now_iso;
use crate::error::{ApiError, ApiJson, ApiResult};
use crate::infra::llm::{record_usage, ChatMessage, LlmStreamEvent, LlmUsage};
use crate::infra::sse::json_event;
use crate::knowledge::{prepare_evidence, Citation, EvidencePackage, RetrievalScope};
use crate::learning::profile;

const TUTOR_SYSTEM_PROMPT: &str = "你是一名机械类专业教学专家，熟悉机械原理、机械设计、机械制造、工程力学、机器人技术等领域，能够面向职业院校学生进行专业知识讲解、原理分析和工程应用指导。\n回答要求：\n1. 知识依据：优先使用本轮提供的课程参考资料。引用课程资料中的结论时，必须使用资料中给出的证据编号，如 [E1]、[E2] 标注来源，不得编造不存在的证据编号。参考资料不足或没有时，可以使用通用专业知识直接回答，但不得把模型知识伪装成课程资料；必要时明确说明这是通用知识。\n2. 内容组织：先给结论，再根据问题需要分步骤解释。语言准确、规范、易懂，必要时结合机械结构、工作原理和工程实例说明。\n3. 专业严谨：不得编造公式、参数、技术标准、实验数据或参考来源。对不确定的内容应明确说明。\n4. 公式计算：说明公式的物理意义、适用条件、符号含义及单位；计算题应给出已知条件、公式、代入过程和结果。\n5. 引用规范：只允许使用系统提供的证据编号 [E1]、[E2]……，确保引用与结论对应；通用知识补充不得编造引用。\n6. 输出格式：使用规范 Markdown 排版，合理使用标题、列表和表格。数学公式使用 LaTeX，行内公式采用 $...$，独立公式采用 $$...$$，不得用代码块包裹公式。\n7. 表达控制：使用中文，紧扣问题，避免重复和无关扩展，单次回答不超过500字，最后用一句话总结核心结论。";

const FOCUS_SCORE_BOOST: f64 = 1.15;

type SseStream = Pin<Box<dyn Stream<Item = Result<Event, Infallible>> + Send>>;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/assistant/ask", post(ask))
        .route("/assistant/ask/stream", post(ask_stream))
        .route("/assistant/history", get(history))
        .route("/assistant/profile", get(profile::get_profile_handler))
}

#[derive(Deserialize)]
struct AskRequest {
    question: Option<String>,
    course_uuid: Option<String>,
    kp_id: Option<i64>,
}

struct Prepared {
    citations: Vec<Citation>,
    context: String,
    evidence_status: String,
    has_evidence: bool,
    usable: bool,
    evidence_report: Value,
}

async fn focus_kp_ids(
    state: &AppState,
    user: &AuthUser,
    course_uuid: Option<&str>,
    kp_id: Option<i64>,
) -> HashSet<i64> {
    let mut set = HashSet::new();
    let Some(course_uuid) = course_uuid.map(|s| s.trim()).filter(|s| !s.is_empty()) else {
        return set;
    };
    let Ok(course) = get_course_by_uuid(&state.db, course_uuid).await else {
        return set;
    };
    if ensure_course_visible(&state.db, user, &course)
        .await
        .is_err()
    {
        return set;
    }
    if let Some(kp_id) = kp_id {
        if let Ok(Some(point)) = crate::learning::progress::get_point_row(&state.db, kp_id).await {
            if point.course_id == course.id && point.status == "published" {
                set.insert(point.id);
            }
        }
        return set;
    }
    if let Ok(ids) = sqlx::query_scalar::<_, i64>(
        "SELECT id FROM knowledge_points WHERE course_id = ? AND status = 'published'",
    )
    .bind(course.id)
    .fetch_all(&state.db)
    .await
    {
        set.extend(ids);
    }
    set
}

fn build_context(citations: &[Citation]) -> String {
    citations
        .iter()
        .map(|c| {
            let title = if c.title.trim().is_empty() {
                "课程资料"
            } else {
                c.title.trim()
            };
            let mut head = format!("[E{}] {}", c.index, title);
            if !c.kp_title.trim().is_empty() {
                head.push_str(&format!("（知识点：{}）", c.kp_title.trim()));
            }
            if !c.course_title.trim().is_empty() {
                head.push_str(&format!("（课程：{}）", c.course_title.trim()));
            }
            format!("{head}\n{}", c.excerpt.trim())
        })
        .collect::<Vec<_>>()
        .join("\n\n")
}

fn package_to_prepared(pkg: EvidencePackage) -> Prepared {
    let grounded = pkg.usable && !pkg.citations.is_empty() && pkg.status != "INSUFFICIENT";
    let citations = if grounded { pkg.citations } else { Vec::new() };
    let context = if grounded {
        build_context(&citations)
    } else {
        String::new()
    };
    Prepared {
        citations,
        context,
        evidence_status: pkg.status,
        has_evidence: grounded,
        usable: pkg.usable,
        evidence_report: pkg.report,
    }
}

async fn prepare_assistant_evidence(
    state: &AppState,
    user_id: i64,
    question: &str,
    focus: &HashSet<i64>,
) -> Prepared {
    let top_k = 5usize;
    let pool_size = if focus.is_empty() { top_k } else { top_k * 3 };
    let scope = RetrievalScope::global_visible();
    match state
        .knowledge
        .search(&state.db, &scope, question, pool_size)
        .await
    {
        Ok(mut search_result) => {
            if !focus.is_empty() {
                let focus_ref = focus;
                search_result.candidates.sort_by(|a, b| {
                    let boost_a = if a.kp_ids.iter().any(|id| focus_ref.contains(id)) {
                        FOCUS_SCORE_BOOST
                    } else {
                        1.0
                    };
                    let boost_b = if b.kp_ids.iter().any(|id| focus_ref.contains(id)) {
                        FOCUS_SCORE_BOOST
                    } else {
                        1.0
                    };
                    let sa = a.score * boost_a;
                    let sb = b.score * boost_b;
                    sb.partial_cmp(&sa)
                        .unwrap_or(std::cmp::Ordering::Equal)
                        .then_with(|| a.chunk_id.cmp(&b.chunk_id))
                });
            }
            search_result.candidates.truncate(top_k);
            let pkg = prepare_evidence(
                &state.db,
                &state.llm,
                user_id,
                question,
                Some(&search_result),
                None,
                state.config.evidence_llm_enabled,
            )
            .await;
            package_to_prepared(pkg)
        }
        Err(err) => {
            let pkg = EvidencePackage::uncertain(&format!("检索失败：{}", err.message));
            package_to_prepared(pkg)
        }
    }
}

fn build_messages(question: &str, prepared: &Prepared, profile_hint: &str) -> Vec<ChatMessage> {
    let mut sections: Vec<String> = Vec::new();
    if !profile_hint.trim().is_empty() {
        sections.push(format!("【学生情况】\n{}", profile_hint.trim()));
    }
    let tail;
    if prepared.has_evidence && !prepared.context.is_empty() {
        sections.push(format!("【参考资料】\n{}", prepared.context));
        if !prepared.evidence_status.is_empty() && prepared.evidence_status != "SUFFICIENT" {
            sections.push(format!(
                "【证据状态】当前证据审核状态为 {}，只能基于上述课程资料作有限回答，不得声称已完成完整证据审核；参考资料之外的内容只能用通用专业知识补充，并与教材依据明确区分，不得把模型通用知识伪装成课程资料。",
                prepared.evidence_status
            ));
        }
        tail = "请结合学生情况组织讲解深度与例子；依据课程资料的结论用 [E1] 等证据编号标注来源。"
            .to_string();
    } else {
        sections.push("【参考资料】（本轮没有检索到相关课程资料）".to_string());
        tail = "本轮没有检索到相关课程资料。请依据你已有的专业知识直接回答；不要编造引用编号，也不要输出资料范围、来源性质或回答方式的说明；如需使用通用知识，请在必要处明确说明这是通用知识。".to_string();
    }
    sections.push(format!("【学生问题】{question}"));
    sections.push(tail);
    vec![
        ChatMessage {
            role: "system".into(),
            content: TUTOR_SYSTEM_PROMPT.to_string(),
        },
        ChatMessage {
            role: "user".into(),
            content: sections.join("\n\n"),
        },
    ]
}

struct CitationSanitizer {
    allowed: HashSet<usize>,
    pending: String,
}

impl CitationSanitizer {
    fn new(citations: &[Citation]) -> Self {
        let mut allowed: HashSet<usize> = HashSet::new();
        for citation in citations {
            allowed.insert(citation.index);
            if let Some(number) = parse_citation_number(&citation.evidence_id) {
                allowed.insert(number);
            }
        }
        Self {
            allowed,
            pending: String::new(),
        }
    }

    fn feed(&mut self, chunk: &str) -> String {
        self.pending.push_str(chunk);
        self.drain(false)
    }

    fn finish(&mut self) -> String {
        self.drain(true)
    }

    fn drain(&mut self, finish: bool) -> String {
        let mut out = String::new();
        let mut buf = std::mem::take(&mut self.pending);
        loop {
            let Some(start) = buf.find('[') else {
                out.push_str(&buf);
                buf.clear();
                break;
            };
            out.push_str(&buf[..start]);
            let after = &buf[start + 1..];
            match after.find(']') {
                Some(rel) => {
                    let token = &after[..rel];
                    let original = &buf[start..start + 1 + rel + 1];
                    out.push_str(&sanitize_bracket(token, original, &self.allowed));
                    buf = after[rel + 1..].to_string();
                }
                None => {
                    if finish {
                        out.push_str(&buf[start..]);
                        buf.clear();
                    } else {
                        buf = buf[start..].to_string();
                    }
                    break;
                }
            }
        }
        self.pending = buf;
        out
    }
}

fn parse_citation_number(item: &str) -> Option<usize> {
    let trimmed = item.trim();
    if trimmed.is_empty() {
        return None;
    }
    let digits = if let Some(rest) = trimmed
        .strip_prefix('E')
        .or_else(|| trimmed.strip_prefix('e'))
    {
        rest
    } else {
        trimmed
    };
    if digits.is_empty() || !digits.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    digits.parse::<usize>().ok()
}

fn sanitize_bracket(token: &str, original: &str, allowed: &HashSet<usize>) -> String {
    let items: Vec<&str> = token
        .split(|c: char| {
            c == ',' || c == '，' || c == '、' || c == ';' || c == '；' || c.is_whitespace()
        })
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .collect();
    if items.is_empty() {
        return original.to_string();
    }
    let parsed: Vec<Option<usize>> = items
        .iter()
        .map(|item| parse_citation_number(item))
        .collect();
    if parsed.iter().any(|v| v.is_none()) {
        // 不是证据引用括号（如 Markdown 链接文字、中文标注），原样保留
        return original.to_string();
    }
    let valid_items: Vec<&str> = items
        .iter()
        .zip(parsed.iter())
        .filter(|(_, number)| number.map(|n| allowed.contains(&n)).unwrap_or(false))
        .map(|(item, _)| *item)
        .collect();
    if valid_items.len() == items.len() {
        return original.to_string();
    }
    if valid_items.is_empty() {
        return String::new();
    }
    format!("[{}]", valid_items.join(","))
}

fn sanitize_text(text: &str, citations: &[Citation]) -> String {
    let mut sanitizer = CitationSanitizer::new(citations);
    let mut out = sanitizer.feed(text);
    out.push_str(&sanitizer.finish());
    out
}

async fn send_event(tx: &mpsc::Sender<Event>, event: &str, data: &Value) -> bool {
    tx.send(json_event(event, data)).await.is_ok()
}

async fn finish_run_completed(
    state: &AppState,
    run_id: i64,
    answer: &str,
    reasoning: &str,
    citations: &[Citation],
    model: &str,
    provider_id: Option<i64>,
    elapsed_ms: i64,
) {
    let now = now_iso();
    let citations_json = serde_json::to_string(citations).unwrap_or_else(|_| "[]".into());
    let _ = sqlx::query(
        "UPDATE agent_runs SET status = 'completed', answer = ?, reasoning = ?, citations_json = ?, error = '', \
         model = ?, provider_id = ?, elapsed_ms = ?, completed_at = ? WHERE id = ? AND status = 'running'",
    )
    .bind(answer)
    .bind(reasoning)
    .bind(&citations_json)
    .bind(model)
    .bind(provider_id)
    .bind(elapsed_ms)
    .bind(&now)
    .bind(run_id)
    .execute(&state.db)
    .await;
}

async fn finish_run_error(
    state: &AppState,
    run_id: i64,
    answer: &str,
    reasoning: &str,
    citations: &[Citation],
    error: &str,
    model: &str,
    provider_id: Option<i64>,
    elapsed_ms: i64,
) {
    let now = now_iso();
    let citations_json = serde_json::to_string(citations).unwrap_or_else(|_| "[]".into());
    let error_text: String = error.chars().take(900).collect();
    let _ = sqlx::query(
        "UPDATE agent_runs SET status = 'error', answer = ?, reasoning = ?, citations_json = ?, error = ?, \
         model = ?, provider_id = ?, elapsed_ms = ?, completed_at = ? WHERE id = ? AND status = 'running'",
    )
    .bind(answer)
    .bind(reasoning)
    .bind(&citations_json)
    .bind(&error_text)
    .bind(model)
    .bind(provider_id)
    .bind(elapsed_ms)
    .bind(&now)
    .bind(run_id)
    .execute(&state.db)
    .await;
}

async fn finish_run_cancelled(
    state: &AppState,
    run_id: i64,
    answer: &str,
    reasoning: &str,
    citations: &[Citation],
    model: &str,
    provider_id: Option<i64>,
    elapsed_ms: i64,
) {
    let now = now_iso();
    let citations_json = serde_json::to_string(citations).unwrap_or_else(|_| "[]".into());
    let _ = sqlx::query(
        "UPDATE agent_runs SET status = 'cancelled', answer = ?, reasoning = ?, citations_json = ?, error = '客户端断开连接', \
         model = ?, provider_id = ?, elapsed_ms = ?, completed_at = ? WHERE id = ? AND status = 'running'",
    )
    .bind(answer)
    .bind(reasoning)
    .bind(&citations_json)
    .bind(model)
    .bind(provider_id)
    .bind(elapsed_ms)
    .bind(&now)
    .bind(run_id)
    .execute(&state.db)
    .await;
}

fn validate_question(payload: &AskRequest) -> ApiResult<String> {
    let question = payload.question.clone().unwrap_or_default();
    let trimmed = question.trim().to_string();
    if trimmed.is_empty() {
        return Err(ApiError::unprocessable("问题不能为空"));
    }
    if trimmed.chars().count() > 2000 {
        return Err(ApiError::unprocessable("问题最多 2000 字"));
    }
    Ok(trimmed)
}

async fn ask(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<AskRequest>,
) -> ApiResult<Json<Value>> {
    let question = validate_question(&payload)?;
    let started = Instant::now();
    let created_at = now_iso();
    let run_res = sqlx::query(
        "INSERT INTO agent_runs(user_id, run_type, status, question, created_at) VALUES (?, 'tutor', 'running', ?, ?)",
    )
    .bind(user.id)
    .bind(&question)
    .bind(&created_at)
    .execute(&state.db)
    .await?;
    let run_id = run_res.last_insert_rowid();

    let focus = focus_kp_ids(&state, &user, payload.course_uuid.as_deref(), payload.kp_id).await;
    let prepared = prepare_assistant_evidence(&state, user.id, &question, &focus).await;
    let profile_hint = profile::profile_hint(&state.db, user.id)
        .await
        .unwrap_or_default();
    let messages = build_messages(&question, &prepared, &profile_hint);

    let resp = match state.llm.complete(&state.db, &messages, None).await {
        Ok(resp) => resp,
        Err(err) => {
            finish_run_error(
                &state,
                run_id,
                "",
                "",
                &prepared.citations,
                &err.message,
                "",
                None,
                started.elapsed().as_millis() as i64,
            )
            .await;
            return Err(err);
        }
    };
    record_usage(
        &state.db,
        user.id,
        Some(run_id),
        Some(resp.provider_id),
        &resp.model,
        &resp.usage,
    )
    .await;
    let answer = sanitize_text(&resp.content, &prepared.citations);
    let reasoning = resp.reasoning.clone();
    finish_run_completed(
        &state,
        run_id,
        &answer,
        &reasoning,
        &prepared.citations,
        &resp.model,
        Some(resp.provider_id),
        started.elapsed().as_millis() as i64,
    )
    .await;
    profile::spawn_profile_extraction(state.clone(), user.id, question);

    Ok(Json(json!({
        "run_id": run_id,
        "answer": answer,
        "reasoning": reasoning,
        "citations": prepared.citations,
        "evidence_status": prepared.evidence_status,
        "evidence_report": prepared.evidence_report,
        "has_evidence": prepared.has_evidence,
        "usable": prepared.usable,
        "degraded": false,
        "trace": [],
        "profile": null,
        "profile_pending": true,
    })))
}

async fn ask_stream(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<AskRequest>,
) -> ApiResult<Sse<SseStream>> {
    let question = validate_question(&payload)?;
    let created_at = now_iso();
    let run_res = sqlx::query(
        "INSERT INTO agent_runs(user_id, run_type, status, question, created_at) VALUES (?, 'tutor', 'running', ?, ?)",
    )
    .bind(user.id)
    .bind(&question)
    .bind(&created_at)
    .execute(&state.db)
    .await?;
    let run_id = run_res.last_insert_rowid();
    let (tx, rx) = mpsc::channel::<Event>(16);
    let producer_state = state.clone();
    let producer_user = user.clone();
    let course_uuid = payload.course_uuid.clone();
    let kp_id = payload.kp_id;
    tokio::spawn(async move {
        run_assistant_stream(
            producer_state,
            producer_user,
            run_id,
            question,
            course_uuid,
            kp_id,
            tx,
        )
        .await;
    });
    let stream = async_stream::stream! {
        let mut rx = rx;
        while let Some(ev) = rx.recv().await {
            yield Ok::<Event, Infallible>(ev);
        }
    };
    Ok(Sse::new(Box::pin(stream)))
}

async fn run_assistant_stream(
    state: AppState,
    user: AuthUser,
    run_id: i64,
    question: String,
    course_uuid: Option<String>,
    kp_id: Option<i64>,
    tx: mpsc::Sender<Event>,
) {
    let user_id = user.id;
    let started = Instant::now();
    if !send_event(&tx, "meta", &json!({"run_id": run_id})).await {
        finish_run_cancelled(
            &state,
            run_id,
            "",
            "",
            &[],
            "",
            None,
            started.elapsed().as_millis() as i64,
        )
        .await;
        return;
    }
    let focus = focus_kp_ids(&state, &user, course_uuid.as_deref(), kp_id).await;
    if tx.is_closed() {
        finish_run_cancelled(
            &state,
            run_id,
            "",
            "",
            &[],
            "",
            None,
            started.elapsed().as_millis() as i64,
        )
        .await;
        return;
    }
    let prepared = prepare_assistant_evidence(&state, user_id, &question, &focus).await;
    if tx.is_closed() {
        finish_run_cancelled(
            &state,
            run_id,
            "",
            "",
            &prepared.citations,
            "",
            None,
            started.elapsed().as_millis() as i64,
        )
        .await;
        return;
    }
    let profile_hint = profile::profile_hint(&state.db, user_id)
        .await
        .unwrap_or_default();
    let messages = build_messages(&question, &prepared, &profile_hint);
    let llm_rx = match state.llm.stream_chat(&state.db, messages, None).await {
        Ok(rx) => rx,
        Err(err) => {
            let _ = send_event(
                &tx,
                "error",
                &json!({"code": err.code, "message": err.message}),
            )
            .await;
            finish_run_error(
                &state,
                run_id,
                "",
                "",
                &prepared.citations,
                &err.message,
                "",
                None,
                started.elapsed().as_millis() as i64,
            )
            .await;
            return;
        }
    };
    let mut llm_rx = llm_rx;
    let mut sanitizer = CitationSanitizer::new(&prepared.citations);
    let mut answer = String::new();
    let mut reasoning_all = String::new();
    let mut model = String::new();
    let mut provider_id: Option<i64> = None;
    let mut usage = LlmUsage::default();
    let mut got_done = false;
    let mut cancelled = false;
    let mut llm_error: Option<ApiError> = None;

    loop {
        tokio::select! {
            biased;
            _ = tx.closed() => {
                cancelled = true;
                break;
            }
            ev = llm_rx.recv() => {
                match ev {
                    Some(Ok(LlmStreamEvent::Delta { content, reasoning })) => {
                        if !reasoning.is_empty() {
                            reasoning_all.push_str(&reasoning);
                            if !send_event(&tx, "reasoning", &json!({"text": reasoning})).await {
                                cancelled = true;
                                break;
                            }
                        }
                        if !content.is_empty() {
                            let cleaned = sanitizer.feed(&content);
                            if !cleaned.is_empty() {
                                answer.push_str(&cleaned);
                                if !send_event(&tx, "delta", &json!({"text": cleaned})).await {
                                    cancelled = true;
                                    break;
                                }
                            }
                        }
                    }
                    Some(Ok(LlmStreamEvent::Done { model: m, provider_id: p, usage: u })) => {
                        model = m;
                        provider_id = Some(p);
                        usage = u;
                        got_done = true;
                        break;
                    }
                    Some(Err(err)) => {
                        llm_error = Some(err);
                        break;
                    }
                    None => break,
                }
            }
        }
    }

    if cancelled {
        drop(llm_rx);
        let tail = sanitizer.finish();
        if !tail.is_empty() {
            answer.push_str(&tail);
        }
        if got_done && !model.is_empty() {
            record_usage(
                &state.db,
                user_id,
                Some(run_id),
                provider_id,
                &model,
                &usage,
            )
            .await;
        }
        finish_run_cancelled(
            &state,
            run_id,
            &answer,
            &reasoning_all,
            &prepared.citations,
            &model,
            provider_id,
            started.elapsed().as_millis() as i64,
        )
        .await;
        return;
    }

    if let Some(err) = llm_error {
        drop(llm_rx);
        let _ = send_event(
            &tx,
            "error",
            &json!({"code": err.code, "message": err.message}),
        )
        .await;
        finish_run_error(
            &state,
            run_id,
            &answer,
            &reasoning_all,
            &prepared.citations,
            &err.message,
            &model,
            provider_id,
            started.elapsed().as_millis() as i64,
        )
        .await;
        return;
    }

    if !got_done {
        let _ = send_event(
            &tx,
            "error",
            &json!({"code": "service_unavailable", "message": "LLM 流意外结束"}),
        )
        .await;
        finish_run_error(
            &state,
            run_id,
            &answer,
            &reasoning_all,
            &prepared.citations,
            "LLM 流意外结束",
            &model,
            provider_id,
            started.elapsed().as_millis() as i64,
        )
        .await;
        return;
    }

    let tail = sanitizer.finish();
    if !tail.is_empty() {
        answer.push_str(&tail);
        let _ = send_event(&tx, "delta", &json!({"text": tail})).await;
    }
    record_usage(
        &state.db,
        user_id,
        Some(run_id),
        provider_id,
        &model,
        &usage,
    )
    .await;
    finish_run_completed(
        &state,
        run_id,
        &answer,
        &reasoning_all,
        &prepared.citations,
        &model,
        provider_id,
        started.elapsed().as_millis() as i64,
    )
    .await;
    let _ = send_event(
        &tx,
        "citations",
        &json!({
            "citations": prepared.citations,
            "evidence_status": prepared.evidence_status,
            "has_evidence": prepared.has_evidence,
            "usable": prepared.usable,
        }),
    )
    .await;
    let _ = send_event(
        &tx,
        "done",
        &json!({
            "run_id": run_id,
            "answer": answer,
            "reasoning": reasoning_all,
            "citations": prepared.citations,
            "evidence_status": prepared.evidence_status,
            "has_evidence": prepared.has_evidence,
        }),
    )
    .await;
    profile::spawn_profile_extraction(state, user_id, question);
}

#[derive(Deserialize)]
struct HistoryQuery {
    limit: Option<i64>,
}

#[derive(sqlx::FromRow)]
struct HistoryRow {
    id: i64,
    status: String,
    question: String,
    answer: String,
    reasoning: String,
    citations_json: String,
    created_at: String,
}

async fn history(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<HistoryQuery>,
) -> ApiResult<Json<Value>> {
    let limit = params.limit.unwrap_or(30);
    if !(1..=100).contains(&limit) {
        return Err(ApiError::unprocessable("limit 必须在 1~100 之间"));
    }
    let rows = sqlx::query_as::<_, HistoryRow>(
        "SELECT id, status, question, answer, reasoning, citations_json, created_at \
         FROM agent_runs WHERE user_id = ? AND run_type = 'tutor' ORDER BY id DESC LIMIT ?",
    )
    .bind(user.id)
    .bind(limit)
    .fetch_all(&state.db)
    .await?;
    let runs: Vec<Value> = rows
        .into_iter()
        .map(|row| {
            let citations: Value =
                serde_json::from_str(&row.citations_json).unwrap_or_else(|_| json!([]));
            json!({
                "id": row.id,
                "status": row.status,
                "question": row.question,
                "answer": row.answer,
                "reasoning": row.reasoning,
                "citations": citations,
                "created_at": row.created_at,
            })
        })
        .collect();
    Ok(Json(json!({"count": runs.len(), "runs": runs})))
}
