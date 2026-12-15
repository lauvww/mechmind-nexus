//! Evidence Engine: deterministic evidence management + optional LLM semantic
//! assessment (six statuses; failure/timeout/invalid output -> UNCERTAIN).

use std::collections::{HashMap, HashSet};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use sqlx::SqlitePool;

use crate::infra::llm::{ChatMessage, LlmClient};

use super::scope;
use super::{Citation, EvidencePackage, SearchHit, SearchResult};

pub const EVIDENCE_STATUSES: [&str; 6] = [
    "SUFFICIENT",
    "PARTIAL",
    "INSUFFICIENT",
    "CONFLICT",
    "INPUT_INSUFFICIENT",
    "UNCERTAIN",
];
pub const CLAIM_SUPPORT_STATUSES: [&str; 5] = [
    "SUPPORTED",
    "PARTIAL",
    "UNSUPPORTED",
    "CONTRADICTED",
    "UNKNOWN",
];
const MAX_EVIDENCE_ITEMS: usize = 8;
const MAX_CONTEXT_CHARS: usize = 6000;
const PARENT_CONTEXT_MAX_CHARS: usize = 4000;
const USABLE_MIN_SCORE: f64 = 0.55;
const USABLE_MIN_RERANK_LOGIT: f64 = 0.0;

const EVIDENCE_LLM_SYSTEM_PROMPT: &str = "你是一名严谨的课程知识证据审核员。你只能依据【候选证据】判断证据对回答问题的支持程度，不得把模型自身记忆或候选证据之外的知识当作知识库证据，也不得编造证据编号。\n要求：\n1. 先识别用户问题需要回答的不同方面（requirements）；\n2. 逐条给出 claim：claim_id、claim（结论/命题）、support_status（SUPPORTED/PARTIAL/UNSUPPORTED/CONTRADICTED/UNKNOWN）、evidence_ids（必须来自候选证据编号）、rationale（支持或缺失依据）、conditions（适用条件/必要参数，数组）；\n3. 识别多条证据之间的实质冲突（conflicts，含 evidence_ids 与说明）；\n4. 识别尚未获得证据支持的方面（unsupported_aspects）；\n5. 如果知识依据存在但用户缺少必要参数/条件才能回答，填入 input_missing，并判定 INPUT_INSUFFICIENT；\n6. 综合判定 status，只能取：SUFFICIENT、PARTIAL、INSUFFICIENT、CONFLICT、INPUT_INSUFFICIENT、UNCERTAIN；\n7. 只输出一个 JSON 对象，不要输出解释文字或 Markdown 代码块，结构：\n{\"status\":\"SUFFICIENT|PARTIAL|INSUFFICIENT|CONFLICT|INPUT_INSUFFICIENT|UNCERTAIN\",\"requirements\":[\"...\"],\"claims\":[{\"claim_id\":\"C1\",\"claim\":\"...\",\"support_status\":\"SUPPORTED|PARTIAL|UNSUPPORTED|CONTRADICTED|UNKNOWN\",\"evidence_ids\":[\"E1\"],\"rationale\":\"...\",\"conditions\":[\"...\"]}],\"conflicts\":[{\"evidence_ids\":[\"E1\",\"E2\"],\"description\":\"...\"}],\"unsupported_aspects\":[\"...\"],\"input_missing\":[\"...\"],\"reason\":\"...\"}";

#[derive(Clone, Debug)]
struct EvidenceItem {
    evidence_id: String,
    chunk_id: i64,
    segment_id: Option<i64>,
    segment_index: Option<i64>,
    title: String,
    text: String,
    parent_content: String,
    neighbor_context: Value,
    heading_paths: Vec<String>,
    kp_ids: Vec<i64>,
    kp_id: Option<i64>,
    kp_title: String,
    course_uuid: String,
    course_title: String,
    content_type: String,
    rank: usize,
    sources: Vec<String>,
    channel_scores: Value,
    fused_score: f64,
    rerank_score: Option<f64>,
    semantic_score: f64,
    parent_recovered: bool,
    conditions: Vec<String>,
}

impl EvidenceItem {
    fn to_json(&self) -> Value {
        json!({
            "evidence_id": self.evidence_id,
            "chunk_id": self.chunk_id,
            "segment_id": self.segment_id,
            "segment_index": self.segment_index,
            "title": self.title,
            "text": self.text,
            "parent_content": self.parent_content,
            "neighbor_context": self.neighbor_context,
            "heading_paths": self.heading_paths,
            "kp_ids": self.kp_ids,
            "course_uuid": self.course_uuid,
            "course_title": self.course_title,
            "content_type": self.content_type,
            "rank": self.rank,
            "sources": self.sources,
            "channel_scores": self.channel_scores,
            "fused_score": self.fused_score,
            "rerank_score": self.rerank_score,
            "semantic_score": self.semantic_score,
            "parent_recovered": self.parent_recovered,
            "conditions": self.conditions,
        })
    }

    fn citation(&self, index: usize) -> Citation {
        Citation {
            index,
            evidence_id: self.evidence_id.clone(),
            chunk_id: self.chunk_id,
            segment_id: self.segment_id,
            segment_index: self.segment_index,
            kp_id: self.kp_id,
            kp_ids: self.kp_ids.clone(),
            title: self.title.clone(),
            excerpt: self.text.chars().take(400).collect(),
            content_type: self.content_type.clone(),
            course_uuid: self.course_uuid.clone(),
            course_title: self.course_title.clone(),
            score: self.fused_score,
            fused_score: self.fused_score,
            rerank_score: self.rerank_score,
            kp_title: self.kp_title.clone(),
            sources: self.sources.clone(),
            heading_paths: self.heading_paths.clone(),
            parent_recovered: self.parent_recovered,
        }
    }
}

fn round3(value: f64) -> f64 {
    (value * 1000.0).round() / 1000.0
}

fn take_chars(text: &str, limit: usize) -> String {
    text.chars().take(limit).collect()
}

fn evidence_usable(items: &[EvidenceItem]) -> bool {
    let Some(top) = items.first() else {
        return false;
    };
    if let Some(logit) = top.rerank_score {
        logit >= USABLE_MIN_RERANK_LOGIT
    } else {
        top.semantic_score >= USABLE_MIN_SCORE
    }
}

// ---------------------------------------------------------------------------
// Citation text validation / sanitizing helpers
// ---------------------------------------------------------------------------

fn parse_citation_number(token: &str) -> Option<String> {
    let trimmed = token.trim();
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
    Some(digits.to_string())
}

fn normalized_allowed<I, S>(allowed_ids: I) -> (HashSet<String>, HashSet<String>)
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut exact = HashSet::new();
    let mut numbers = HashSet::new();
    for raw in allowed_ids {
        let value = raw.as_ref().trim();
        if value.is_empty() {
            continue;
        }
        exact.insert(value.to_string());
        exact.insert(value.to_ascii_lowercase());
        if let Some(num) = parse_citation_number(value) {
            numbers.insert(num);
        }
    }
    (exact, numbers)
}

fn citation_item_allowed(item: &str, exact: &HashSet<String>, numbers: &HashSet<String>) -> bool {
    if exact.contains(item) || exact.contains(&item.to_ascii_lowercase()) {
        return true;
    }
    match parse_citation_number(item) {
        Some(num) => numbers.contains(&num),
        None => false,
    }
}

fn split_bracket_items(token: &str) -> Vec<&str> {
    token
        .split(|c: char| matches!(c, ',' | '，' | '、' | ';' | '；') || c.is_whitespace())
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .collect()
}

/// Validate citation markers such as `[E1]`, `[E1,E2]` or `[1]` in text.
/// Returns a list of error messages (empty means all cited evidence IDs exist).
pub fn validate_citation_text<I, S>(text: &str, allowed_ids: I) -> Vec<String>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let (exact, numbers) = normalized_allowed(allowed_ids);
    let mut errors: Vec<String> = Vec::new();
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0usize;
    while i < chars.len() {
        if chars[i] == '[' {
            if let Some(rel) = chars[i + 1..].iter().position(|c| *c == ']') {
                let token: String = chars[i + 1..i + 1 + rel].iter().collect();
                let items = split_bracket_items(&token);
                let parsed: Vec<Option<String>> = items
                    .iter()
                    .map(|item| parse_citation_number(item))
                    .collect();
                if !items.is_empty() && parsed.iter().all(|p| p.is_some()) {
                    for item in &items {
                        if !citation_item_allowed(item, &exact, &numbers) {
                            errors.push(format!("引用不存在的证据编号 {item}"));
                        }
                    }
                }
                i = i + 1 + rel + 1;
                continue;
            }
        }
        i += 1;
    }
    errors
}

/// Remove invalid citation items from bracket citation markers in text.
pub fn sanitize<I, S>(text: &str, allowed_ids: I) -> String
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let (exact, numbers) = normalized_allowed(allowed_ids);
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::new();
    let mut i = 0usize;
    while i < chars.len() {
        if chars[i] == '[' {
            if let Some(rel) = chars[i + 1..].iter().position(|c| *c == ']') {
                let token: String = chars[i + 1..i + 1 + rel].iter().collect();
                let items = split_bracket_items(&token);
                let parsed: Vec<Option<String>> = items
                    .iter()
                    .map(|item| parse_citation_number(item))
                    .collect();
                if !items.is_empty() && parsed.iter().all(|p| p.is_some()) {
                    let valid: Vec<&str> = items
                        .iter()
                        .zip(parsed.iter())
                        .filter(|(item, _)| citation_item_allowed(item, &exact, &numbers))
                        .map(|(item, _)| *item)
                        .collect();
                    if valid.len() == items.len() {
                        out.push('[');
                        out.push_str(&token);
                        out.push(']');
                    } else if !valid.is_empty() {
                        out.push('[');
                        out.push_str(&valid.join(","));
                        out.push(']');
                    }
                    i = i + 1 + rel + 1;
                    continue;
                }
                out.push('[');
                out.push_str(&token);
                out.push(']');
                i = i + 1 + rel + 1;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

// ---------------------------------------------------------------------------
// Deterministic evidence pack construction
// ---------------------------------------------------------------------------

async fn build_items(
    pool: &SqlitePool,
    search_result: &SearchResult,
) -> (Vec<EvidenceItem>, Vec<String>, bool) {
    let mut errors: Vec<String> = Vec::new();
    let candidates: Vec<&SearchHit> = search_result
        .candidates
        .iter()
        .take(MAX_EVIDENCE_ITEMS)
        .collect();
    if candidates.is_empty() {
        return (Vec::new(), errors, false);
    }
    let ids: Vec<i64> = candidates.iter().map(|c| c.chunk_id).collect();

    let mut verified_ids: HashSet<i64> = HashSet::new();
    let mut scope_error = false;
    if let Some(scope_obj) = search_result.scope() {
        match scope::chunk_links(pool, &scope_obj, &ids).await {
            Ok(links) => {
                for link in links {
                    verified_ids.insert(link.chunk_id);
                }
            }
            Err(err) => {
                errors.push(format!("证据归属校验失败：{}", err.message));
                scope_error = true;
            }
        }
    }

    let mut existing_ids: HashSet<i64> = HashSet::new();
    for chunk_id in &ids {
        match sqlx::query_scalar::<_, i64>("SELECT id FROM knowledge_chunks WHERE id = ?")
            .bind(chunk_id)
            .fetch_optional(pool)
            .await
        {
            Ok(Some(id)) => {
                existing_ids.insert(id);
            }
            Ok(None) => {}
            Err(err) => {
                errors.push(format!("证据查询失败：{err}"));
                scope_error = true;
            }
        }
    }

    let mut items: Vec<EvidenceItem> = Vec::new();
    let mut seen_chunks: HashSet<i64> = HashSet::new();
    for candidate in candidates {
        let chunk_id = candidate.chunk_id;
        if seen_chunks.contains(&chunk_id) {
            continue;
        }
        if !existing_ids.contains(&chunk_id) {
            errors.push(format!("chunk {chunk_id} 不存在"));
            continue;
        }
        if search_result.scope().is_some() {
            if !verified_ids.contains(&chunk_id) {
                errors.push(format!(
                    "chunk {chunk_id} 不属于当前检索范围 {}",
                    search_result.scope_key
                ));
                continue;
            }
        }
        seen_chunks.insert(chunk_id);

        let mut segment_id = candidate.segment_id;
        let mut segment_index = candidate.segment_index;
        let mut neighbor_context = json!({
            "heading_path": candidate.heading_paths.first().cloned().unwrap_or_default(),
            "before": "",
            "after": "",
            "position": "",
        });
        let mut segment_text = candidate.segment_text.clone();
        if let Some(sid) = segment_id {
            let row: Option<(i64, i64, String, String, String)> = sqlx::query_as(
                "SELECT chunk_id, segment_index, content, context_json, heading_path FROM semantic_segments WHERE id = ?",
            )
            .bind(sid)
            .fetch_optional(pool)
            .await
            .unwrap_or(None);
            if let Some((row_chunk_id, row_index, row_content, context_json, heading_path)) = row {
                if row_chunk_id == chunk_id {
                    segment_index = Some(row_index);
                    if segment_text.trim().is_empty() {
                        segment_text = row_content;
                    }
                    let ctx: Value =
                        serde_json::from_str(&context_json).unwrap_or_else(|_| json!({}));
                    let heading = ctx
                        .get("heading_path")
                        .and_then(|v| v.as_str())
                        .filter(|s| !s.is_empty())
                        .map(|s| s.to_string())
                        .unwrap_or_else(|| {
                            if heading_path.is_empty() {
                                candidate.heading_paths.first().cloned().unwrap_or_default()
                            } else {
                                heading_path
                            }
                        });
                    neighbor_context = json!({
                        "heading_path": heading,
                        "before": take_chars(ctx.get("before").and_then(|v| v.as_str()).unwrap_or(""), 180),
                        "after": take_chars(ctx.get("after").and_then(|v| v.as_str()).unwrap_or(""), 180),
                        "position": ctx.get("position").and_then(|v| v.as_str()).unwrap_or(""),
                    });
                } else {
                    segment_id = None;
                    segment_index = None;
                }
            } else {
                segment_id = None;
                segment_index = None;
            }
        }

        let parent_content = take_chars(candidate.text.trim(), PARENT_CONTEXT_MAX_CHARS);
        let text = if !segment_text.trim().is_empty() {
            segment_text.trim().to_string()
        } else {
            candidate.text.trim().to_string()
        };
        let kp_ids = candidate.kp_ids.clone();
        let kp_id = candidate.kp_id.or_else(|| kp_ids.first().copied());
        let rank = items.len() + 1;
        let evidence_id = format!("E{rank}");
        let parent_recovered = segment_id.is_some();
        items.push(EvidenceItem {
            evidence_id,
            chunk_id,
            segment_id,
            segment_index,
            title: candidate.title.clone(),
            text,
            parent_content,
            neighbor_context,
            heading_paths: candidate.heading_paths.clone(),
            kp_ids,
            kp_id,
            kp_title: candidate.kp_title.clone(),
            course_uuid: candidate.course_uuid.clone(),
            course_title: candidate.course_title.clone(),
            content_type: candidate.content_type.clone(),
            rank,
            sources: candidate.sources.clone(),
            channel_scores: candidate.channel_scores.clone(),
            fused_score: candidate.fused_score,
            rerank_score: candidate.rerank_score,
            semantic_score: candidate.semantic_score,
            parent_recovered,
            conditions: Vec::new(),
        });
    }
    (items, errors, scope_error)
}

fn build_context(items: &[EvidenceItem]) -> String {
    let mut blocks: Vec<String> = Vec::new();
    let mut used = 0usize;
    for item in items {
        if used >= MAX_CONTEXT_CHARS {
            break;
        }
        let remaining = MAX_CONTEXT_CHARS - used;
        let source_title = if item.course_title.is_empty() {
            item.title.clone()
        } else {
            format!("{} · {}", item.course_title, item.title)
        };
        let mut parts: Vec<String> = Vec::new();
        if item.segment_id.is_some() {
            parts.push(format!("【命中片段】{}", item.text.trim()));
            let before = item
                .neighbor_context
                .get("before")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim();
            let after = item
                .neighbor_context
                .get("after")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim();
            if !before.is_empty() || !after.is_empty() {
                let mut neighbor: Vec<String> = Vec::new();
                if !before.is_empty() {
                    neighbor.push(format!("前文：{before}"));
                }
                if !after.is_empty() {
                    neighbor.push(format!("后文：{after}"));
                }
                parts.push(format!("【相邻上下文】{}", neighbor.join("；")));
            }
            if !item.parent_content.trim().is_empty() {
                parts.push(format!("【所属完整内容】{}", item.parent_content.trim()));
            }
        } else {
            parts.push(item.text.trim().to_string());
        }
        let mut block = format!(
            "[{}] 《{}》\n{}",
            item.evidence_id,
            source_title,
            parts.join("\n")
        );
        if block.chars().count() > remaining {
            block = take_chars(&block, remaining);
        }
        if block.trim().is_empty() {
            break;
        }
        used += block.chars().count();
        blocks.push(block);
        if used >= MAX_CONTEXT_CHARS {
            break;
        }
    }
    blocks.join("\n\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extract_json_object_handles_fences_and_text() {
        assert!(extract_json_object("{\"status\":\"UNCERTAIN\"}").is_ok());
        let fenced = "```json\n{\"status\":\"PARTIAL\"}\n```";
        let value = extract_json_object(fenced).expect("fenced json");
        assert_eq!(
            value.get("status").and_then(|v| v.as_str()),
            Some("PARTIAL")
        );
        let wrapped = "prefix text {\"status\":\"SUFFICIENT\"} suffix";
        let value = extract_json_object(wrapped).expect("wrapped json");
        assert_eq!(
            value.get("status").and_then(|v| v.as_str()),
            Some("SUFFICIENT")
        );
        assert!(extract_json_object("not json at all").is_err());
    }

    #[test]
    fn validate_citation_text_and_sanitize() {
        let errors = validate_citation_text("结论见 [E1]，另见 [E2] 与 [E9]。", ["E1", "E2"]);
        assert_eq!(errors.len(), 1);
        assert!(errors[0].contains("E9"));
        assert!(validate_citation_text("见 [E1,E2] 和 [1]", ["E1", "E2"]).is_empty());
        let cleaned = sanitize("依据 [E1,E9] 与 [E2]，以及 [说明]。", ["E1", "E2"]);
        assert_eq!(cleaned, "依据 [E1] 与 [E2]，以及 [说明]。");
        let cleaned = sanitize("依据 [E9]。", ["E1"]);
        assert_eq!(cleaned, "依据 。");
    }

    #[test]
    fn validate_llm_output_rejects_fabricated_ids_and_downgrades() {
        let mut allowed = HashSet::new();
        allowed.insert("E1".to_string());
        let raw = serde_json::json!({
            "status": "SUFFICIENT",
            "requirements": ["组成"],
            "claims": [{
                "claim_id": "C1",
                "claim": "机械臂由基座和连杆组成",
                "support_status": "SUPPORTED",
                "evidence_ids": ["E1", "E999"],
                "rationale": "E1 支持"
            }],
            "conflicts": [{"evidence_ids": ["E404"], "description": "虚构冲突"}],
            "unsupported_aspects": [],
            "input_missing": [],
            "reason": "ok"
        });
        let assessment = validate_llm_output(&raw, &allowed).expect("valid assessment");
        assert_eq!(assessment.status, "CONFLICT");
        assert!(assessment
            .validation_errors
            .iter()
            .any(|e| e.contains("E999")));
        assert!(assessment
            .validation_errors
            .iter()
            .any(|e| e.contains("E404")));
        assert_eq!(
            assessment.claims[0]["evidence_ids"],
            serde_json::json!(["E1"])
        );
        assert!(assessment.conflicts[0]["evidence_ids"]
            .as_array()
            .unwrap()
            .is_empty());

        let only_invalid = serde_json::json!({
            "status": "SUFFICIENT",
            "claims": [{
                "claim_id": "C1",
                "claim": "无依据结论",
                "support_status": "SUPPORTED",
                "evidence_ids": ["E999"]
            }]
        });
        let assessment = validate_llm_output(&only_invalid, &allowed).expect("assessment");
        assert_ne!(assessment.status, "SUFFICIENT");
        assert_eq!(assessment.claims[0]["support_status"], "UNKNOWN");

        let partial_claim = serde_json::json!({
            "status": "SUFFICIENT",
            "claims": [{
                "claim_id": "C1",
                "claim": "部分支持",
                "support_status": "PARTIAL",
                "evidence_ids": ["E1"]
            }]
        });
        let assessment = validate_llm_output(&partial_claim, &allowed).expect("assessment");
        assert_eq!(assessment.status, "PARTIAL");

        let missing_input = serde_json::json!({
            "status": "SUFFICIENT",
            "claims": [{
                "claim_id": "C1",
                "claim": "ok",
                "support_status": "SUPPORTED",
                "evidence_ids": ["E1"]
            }],
            "input_missing": ["缺少载荷参数"]
        });
        let assessment = validate_llm_output(&missing_input, &allowed).expect("assessment");
        assert_eq!(assessment.status, "INPUT_INSUFFICIENT");

        let no_claims = serde_json::json!({"status": "SUFFICIENT", "claims": []});
        let assessment = validate_llm_output(&no_claims, &allowed).expect("assessment");
        assert_eq!(assessment.status, "UNCERTAIN");

        let bad_status = serde_json::json!({"status": "MADE_UP", "claims": []});
        assert!(validate_llm_output(&bad_status, &allowed).is_err());
    }
}

// ---------------------------------------------------------------------------
// LLM semantic evidence assessment
// ---------------------------------------------------------------------------

fn extract_json_object(text: &str) -> Result<Value, String> {
    let mut raw = text.trim().to_string();
    if raw.starts_with("```") {
        let lines: Vec<&str> = raw.lines().collect();
        let mut start = 0usize;
        if lines.first().map(|l| l.starts_with("```")).unwrap_or(false) {
            start = 1;
        }
        let mut end = lines.len();
        if lines
            .last()
            .map(|l| l.trim().starts_with("```"))
            .unwrap_or(false)
        {
            end = end.saturating_sub(1);
        }
        if start <= end {
            raw = lines[start..end].join("\n").trim().to_string();
        }
    }
    let parsed: Result<Value, _> = serde_json::from_str(&raw);
    let value = match parsed {
        Ok(value) => value,
        Err(_) => {
            let start = raw
                .find('{')
                .ok_or_else(|| "输出中未找到 JSON 对象".to_string())?;
            let end = raw
                .rfind('}')
                .ok_or_else(|| "输出中未找到 JSON 对象".to_string())?;
            if end <= start {
                return Err("输出中未找到 JSON 对象".to_string());
            }
            serde_json::from_str(&raw[start..=end]).map_err(|e| format!("JSON 解析失败：{e}"))?
        }
    };
    if !value.is_object() {
        return Err("输出不是 JSON 对象".to_string());
    }
    Ok(value)
}

fn as_string_list(value: Option<&Value>) -> Vec<String> {
    match value {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::String(s)) => {
            let trimmed = s.trim();
            if trimmed.is_empty() {
                Vec::new()
            } else {
                vec![trimmed.to_string()]
            }
        }
        Some(Value::Array(items)) => items
            .iter()
            .filter_map(|item| match item {
                Value::Null => None,
                Value::String(s) => {
                    let trimmed = s.trim();
                    if trimmed.is_empty() {
                        None
                    } else {
                        Some(trimmed.to_string())
                    }
                }
                other => {
                    let text = other.to_string();
                    if text.trim().is_empty() {
                        None
                    } else {
                        Some(text)
                    }
                }
            })
            .collect(),
        Some(other) => {
            let text = other.to_string();
            if text.trim().is_empty() {
                Vec::new()
            } else {
                vec![text]
            }
        }
    }
}

#[derive(Default)]
struct SemanticAssessment {
    status: String,
    requirements: Vec<String>,
    claims: Vec<Value>,
    conflicts: Vec<Value>,
    unsupported_aspects: Vec<String>,
    input_missing: Vec<String>,
    reason: String,
    validation_errors: Vec<String>,
}

fn validate_llm_output(
    raw: &Value,
    allowed_ids: &HashSet<String>,
) -> Result<SemanticAssessment, String> {
    let status_raw = raw
        .get("status")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_ascii_uppercase();
    if !EVIDENCE_STATUSES.contains(&status_raw.as_str()) {
        return Err(format!("非法 Evidence 状态：{status_raw}"));
    }
    let mut status = status_raw;
    let mut validation_errors: Vec<String> = Vec::new();
    let requirements = as_string_list(raw.get("requirements").or_else(|| raw.get("aspects")));
    let claims_raw = raw.get("claims").cloned().unwrap_or_else(|| json!([]));
    let claims_array = claims_raw
        .as_array()
        .ok_or_else(|| "claims 必须是数组".to_string())?;
    let mut claims: Vec<Value> = Vec::new();
    let mut used_claim_ids: HashSet<String> = HashSet::new();
    for (index, item) in claims_array.iter().enumerate() {
        let Some(obj) = item.as_object() else {
            validation_errors.push(format!("claim[{}] 不是对象，已忽略", index + 1));
            continue;
        };
        let mut claim_id = obj
            .get("claim_id")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        if claim_id.is_empty() || used_claim_ids.contains(&claim_id) {
            let mut n = claims.len() + 1;
            loop {
                let candidate = format!("C{n}");
                if !used_claim_ids.contains(&candidate) {
                    claim_id = candidate;
                    break;
                }
                n += 1;
            }
        }
        used_claim_ids.insert(claim_id.clone());
        let mut support = obj
            .get("support_status")
            .and_then(|v| v.as_str())
            .unwrap_or("UNKNOWN")
            .trim()
            .to_ascii_uppercase();
        if !CLAIM_SUPPORT_STATUSES.contains(&support.as_str()) {
            validation_errors.push(format!(
                "claim {} support_status 非法（{}），改为 UNKNOWN",
                claim_id, support
            ));
            support = "UNKNOWN".to_string();
        }
        let original_ids = as_string_list(obj.get("evidence_ids"));
        let mut valid_ids: Vec<String> = Vec::new();
        for evidence_id in original_ids {
            if allowed_ids.contains(&evidence_id) {
                if !valid_ids.contains(&evidence_id) {
                    valid_ids.push(evidence_id);
                }
            } else {
                validation_errors.push(format!(
                    "claim {} 引用不存在的证据 {}（已剔除）",
                    claim_id, evidence_id
                ));
            }
        }
        if (support == "SUPPORTED" || support == "PARTIAL") && valid_ids.is_empty() {
            validation_errors.push(format!(
                "claim {} 无有效证据引用，support_status 降为 UNKNOWN",
                claim_id
            ));
            support = "UNKNOWN".to_string();
        }
        let claim_text = obj
            .get("claim")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        if claim_text.is_empty() {
            validation_errors.push(format!("claim {} 缺少 claim 内容", claim_id));
            continue;
        }
        let rationale = obj
            .get("rationale")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        let conditions = as_string_list(obj.get("conditions"));
        claims.push(json!({
            "claim_id": claim_id,
            "claim": claim_text,
            "support_status": support,
            "evidence_ids": valid_ids,
            "rationale": rationale,
            "conditions": conditions,
        }));
    }

    let conflicts_raw = raw.get("conflicts").cloned().unwrap_or_else(|| json!([]));
    let conflicts_array = conflicts_raw
        .as_array()
        .ok_or_else(|| "conflicts 必须是数组".to_string())?;
    let mut conflicts: Vec<Value> = Vec::new();
    for (index, item) in conflicts_array.iter().enumerate() {
        let (mut description, ids_raw): (String, Vec<String>) = match item {
            Value::String(s) => (s.trim().to_string(), Vec::new()),
            Value::Object(obj) => {
                let desc = obj
                    .get("description")
                    .or_else(|| obj.get("detail"))
                    .or_else(|| obj.get("claim"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim()
                    .to_string();
                (desc, as_string_list(obj.get("evidence_ids")))
            }
            _ => continue,
        };
        let mut valid_ids: Vec<String> = Vec::new();
        for evidence_id in &ids_raw {
            if allowed_ids.contains(evidence_id) {
                if !valid_ids.contains(evidence_id) {
                    valid_ids.push(evidence_id.clone());
                }
            } else {
                validation_errors.push(format!(
                    "conflict[{}] 引用不存在的证据 {}（已剔除）",
                    index + 1,
                    evidence_id
                ));
            }
        }
        if description.is_empty() && !valid_ids.is_empty() {
            description = "证据之间存在冲突".to_string();
        }
        if description.is_empty() {
            continue;
        }
        conflicts.push(json!({"evidence_ids": valid_ids, "description": description}));
    }

    let unsupported_aspects = as_string_list(raw.get("unsupported_aspects"));
    let input_missing = as_string_list(raw.get("input_missing"));
    let reason = raw
        .get("reason")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();

    if !conflicts.is_empty() && status != "CONFLICT" {
        validation_errors.push(format!("存在实质冲突，状态从 {} 改为 CONFLICT", status));
        status = "CONFLICT".to_string();
    }
    if !input_missing.is_empty() && (status == "SUFFICIENT" || status == "PARTIAL") {
        validation_errors.push(format!(
            "存在必要输入缺失，状态从 {} 改为 INPUT_INSUFFICIENT",
            status
        ));
        status = "INPUT_INSUFFICIENT".to_string();
    }
    if status == "SUFFICIENT" {
        if claims.is_empty() {
            validation_errors.push("SUFFICIENT 缺少任何 claim，降为 UNCERTAIN".to_string());
            status = "UNCERTAIN".to_string();
        } else if claims
            .iter()
            .any(|claim| claim.get("support_status").and_then(|v| v.as_str()) != Some("SUPPORTED"))
        {
            validation_errors
                .push("存在未完全支持的 claim，状态从 SUFFICIENT 降为 PARTIAL".to_string());
            status = "PARTIAL".to_string();
        } else if !unsupported_aspects.is_empty() {
            validation_errors.push("存在未覆盖方面，状态从 SUFFICIENT 降为 PARTIAL".to_string());
            status = "PARTIAL".to_string();
        }
    }
    if (status == "SUFFICIENT" || status == "PARTIAL") && claims.is_empty() {
        validation_errors.push("无 claim 支撑，状态改为 UNCERTAIN".to_string());
        status = "UNCERTAIN".to_string();
    }
    if status == "CONFLICT" && conflicts.is_empty() {
        validation_errors.push("CONFLICT 缺少冲突说明，状态改为 UNCERTAIN".to_string());
        status = "UNCERTAIN".to_string();
    }
    Ok(SemanticAssessment {
        status,
        requirements,
        claims,
        conflicts,
        unsupported_aspects,
        input_missing,
        reason: if reason.is_empty() {
            "LLM 语义证据评估完成".to_string()
        } else {
            reason
        },
        validation_errors,
    })
}

fn validate_evidence_ids_in_report(
    claims: &[Value],
    conflicts: &[Value],
    allowed_ids: &HashSet<String>,
) -> Vec<String> {
    let mut errors = Vec::new();
    for (index, claim) in claims.iter().enumerate() {
        if let Some(ids) = claim.get("evidence_ids").and_then(|v| v.as_array()) {
            for id in ids {
                let text = id.as_str().unwrap_or("");
                if !allowed_ids.contains(text) {
                    errors.push(format!("claim[{}] 引用未知证据编号 {}", index, text));
                }
            }
        }
    }
    for (index, conflict) in conflicts.iter().enumerate() {
        if let Some(ids) = conflict.get("evidence_ids").and_then(|v| v.as_array()) {
            for id in ids {
                let text = id.as_str().unwrap_or("");
                if !allowed_ids.contains(text) {
                    errors.push(format!("conflict[{}] 引用未知证据编号 {}", index, text));
                }
            }
        }
    }
    errors
}

fn llm_messages(query: &str, items: &[EvidenceItem]) -> Vec<ChatMessage> {
    let payload: Vec<Value> = items
        .iter()
        .map(|item| {
            json!({
                "evidence_id": item.evidence_id,
                "title": item.title,
                "segment_text": take_chars(&item.text, 1200),
                "parent_content": take_chars(&item.parent_content, 1600),
                "neighbor_context": item.neighbor_context,
                "heading_paths": item.heading_paths,
                "kp_ids": item.kp_ids,
            })
        })
        .collect();
    let user = format!(
        "【用户问题】\n{}\n\n【候选证据】\n{}\n\n请只依据以上候选证据完成语义证据评估并输出 JSON。",
        query,
        serde_json::to_string_pretty(&payload).unwrap_or_else(|_| "[]".to_string())
    );
    vec![
        ChatMessage {
            role: "system".into(),
            content: EVIDENCE_LLM_SYSTEM_PROMPT.to_string(),
        },
        ChatMessage {
            role: "user".into(),
            content: user,
        },
    ]
}

struct ReportState {
    status: String,
    query: String,
    scope_key: String,
    usable: bool,
    llm_used: bool,
    llm_degraded: bool,
    degraded_reason: String,
    reason: String,
    requirements: Vec<String>,
    claims: Vec<Value>,
    conflicts: Vec<Value>,
    unsupported_aspects: Vec<String>,
    input_missing: Vec<String>,
    validation_errors: Vec<String>,
    timings_ms: HashMap<String, f64>,
    items: Vec<EvidenceItem>,
    citations: Vec<Citation>,
    evidence_ids: Vec<String>,
}

impl ReportState {
    fn new(query: &str, scope_key: &str) -> Self {
        Self {
            status: "UNCERTAIN".to_string(),
            query: query.to_string(),
            scope_key: scope_key.to_string(),
            usable: false,
            llm_used: false,
            llm_degraded: false,
            degraded_reason: String::new(),
            reason: String::new(),
            requirements: Vec::new(),
            claims: Vec::new(),
            conflicts: Vec::new(),
            unsupported_aspects: Vec::new(),
            input_missing: Vec::new(),
            validation_errors: Vec::new(),
            timings_ms: HashMap::new(),
            items: Vec::new(),
            citations: Vec::new(),
            evidence_ids: Vec::new(),
        }
    }

    fn to_json(&self) -> Value {
        let evidence: Vec<Value> = self.items.iter().map(|item| item.to_json()).collect();
        let citations: Vec<Value> = self
            .citations
            .iter()
            .map(|c| serde_json::to_value(c).unwrap_or_else(|_| json!({})))
            .collect();
        let timings: serde_json::Map<String, Value> = self
            .timings_ms
            .iter()
            .map(|(k, v)| (k.clone(), json!(round3(*v))))
            .collect();
        json!({
            "status": self.status,
            "query": self.query,
            "scope_key": self.scope_key,
            "usable": self.usable,
            "llm_used": self.llm_used,
            "llm_degraded": self.llm_degraded,
            "degraded_reason": self.degraded_reason,
            "reason": self.reason,
            "requirements": self.requirements,
            "claims": self.claims,
            "conflicts": self.conflicts,
            "unsupported_aspects": self.unsupported_aspects,
            "input_missing": self.input_missing,
            "evidence": evidence,
            "citations": citations,
            "evidence_ids": self.evidence_ids,
            "validation_errors": self.validation_errors,
            "timings_ms": timings,
        })
    }

    fn into_package(mut self, context: String) -> EvidencePackage {
        let report = self.to_json();
        let status = self.status.clone();
        let usable = self.usable;
        let citations = std::mem::take(&mut self.citations);
        let evidence_ids = std::mem::take(&mut self.evidence_ids);
        EvidencePackage {
            status,
            usable,
            citations,
            evidence_ids,
            context,
            report,
        }
    }
}

pub async fn prepare(
    pool: &SqlitePool,
    llm: &LlmClient,
    _user_id: i64,
    query: &str,
    search_result: Option<&SearchResult>,
    search_error: Option<&str>,
    use_llm: bool,
) -> EvidencePackage {
    let started = Instant::now();
    let scope_key = search_result
        .map(|r| r.scope_key.clone())
        .unwrap_or_default();
    let mut state = ReportState::new(query, &scope_key);

    // B4: search error / encoder unavailable must be UNCERTAIN, never INSUFFICIENT.
    if let Some(err) = search_error {
        state.status = "UNCERTAIN".to_string();
        state.usable = false;
        state.llm_degraded = false;
        state.degraded_reason = "search_error".to_string();
        state.reason = format!("检索不可用：{err}");
        state.timings_ms.insert(
            "total_ms".to_string(),
            started.elapsed().as_secs_f64() * 1000.0,
        );
        return state.into_package(String::new());
    }
    let Some(result) = search_result else {
        state.status = "UNCERTAIN".to_string();
        state.reason = "缺少检索结果，无法确认证据充分性".to_string();
        state.degraded_reason = "missing_search_result".to_string();
        state.timings_ms.insert(
            "total_ms".to_string(),
            started.elapsed().as_secs_f64() * 1000.0,
        );
        return state.into_package(String::new());
    };

    let (items, verify_errors, scope_error) = build_items(pool, result).await;
    state.validation_errors.extend(verify_errors);
    state.evidence_ids = items.iter().map(|i| i.evidence_id.clone()).collect();
    state.citations = items
        .iter()
        .enumerate()
        .map(|(i, item)| item.citation(i + 1))
        .collect();
    state.usable = evidence_usable(&items);
    let context = build_context(&items);
    state.items = items;
    state.timings_ms.insert(
        "deterministic_ms".to_string(),
        started.elapsed().as_secs_f64() * 1000.0,
    );

    if scope_error {
        state.status = "UNCERTAIN".to_string();
        state.reason = "证据归属校验失败，无法确认证据充分性".to_string();
        state.degraded_reason = "ownership_verification_failed".to_string();
        state.timings_ms.insert(
            "total_ms".to_string(),
            started.elapsed().as_secs_f64() * 1000.0,
        );
        return state.into_package(context);
    }

    if state.items.is_empty() {
        state.status = "INSUFFICIENT".to_string();
        state.usable = false;
        state.reason = "检索无候选内容".to_string();
        state.timings_ms.insert(
            "total_ms".to_string(),
            started.elapsed().as_secs_f64() * 1000.0,
        );
        return state.into_package(context);
    }

    if !use_llm {
        state.status = "UNCERTAIN".to_string();
        state.llm_used = false;
        state.llm_degraded = false;
        state.degraded_reason = "evidence_llm_disabled".to_string();
        state.reason =
            "未执行 LLM 语义证据评估；确定性证据包已整理，语义充分性无法确认".to_string();
        state.timings_ms.insert(
            "total_ms".to_string(),
            started.elapsed().as_secs_f64() * 1000.0,
        );
        return state.into_package(context);
    }

    let messages = llm_messages(query, &state.items);
    let llm_started = Instant::now();
    let timeout_secs = llm.config.llm_timeout_seconds.max(1);
    let completion = tokio::time::timeout(
        Duration::from_secs(timeout_secs),
        llm.complete(pool, &messages, Some(1600)),
    )
    .await;
    state.timings_ms.insert(
        "llm_ms".to_string(),
        llm_started.elapsed().as_secs_f64() * 1000.0,
    );
    let content = match completion {
        Err(_) => {
            state.status = "UNCERTAIN".to_string();
            state.llm_used = false;
            state.llm_degraded = true;
            state.degraded_reason = "evidence_llm_timeout".to_string();
            state.reason =
                "LLM 语义证据评估超时，仅完成确定性证据整理；不能确认回答充分性".to_string();
            state.timings_ms.insert(
                "total_ms".to_string(),
                started.elapsed().as_secs_f64() * 1000.0,
            );
            return state.into_package(context);
        }
        Ok(Err(err)) => {
            state.status = "UNCERTAIN".to_string();
            state.llm_used = false;
            state.llm_degraded = true;
            let brief = take_chars(&err.message, 160);
            state.degraded_reason = format!("evidence_llm_error:{brief}");
            state.reason =
                "LLM 语义证据评估不可用，仅完成确定性证据整理；不能确认回答充分性".to_string();
            state.timings_ms.insert(
                "total_ms".to_string(),
                started.elapsed().as_secs_f64() * 1000.0,
            );
            return state.into_package(context);
        }
        Ok(Ok(resp)) => resp.content,
    };
    if content.trim().is_empty() {
        state.status = "UNCERTAIN".to_string();
        state.llm_used = false;
        state.llm_degraded = true;
        state.degraded_reason = "llm_empty_output".to_string();
        state.reason = "LLM 语义证据评估返回空内容，无法确认证据充分性".to_string();
        state.timings_ms.insert(
            "total_ms".to_string(),
            started.elapsed().as_secs_f64() * 1000.0,
        );
        return state.into_package(context);
    }

    let allowed_ids: HashSet<String> = state.evidence_ids.iter().cloned().collect();
    let parsed =
        extract_json_object(&content).and_then(|value| validate_llm_output(&value, &allowed_ids));
    match parsed {
        Ok(assessment) => {
            state.status = assessment.status;
            state.requirements = assessment.requirements;
            state.claims = assessment.claims;
            state.conflicts = assessment.conflicts;
            state.unsupported_aspects = assessment.unsupported_aspects;
            state.input_missing = assessment.input_missing;
            state.reason = assessment.reason;
            state.validation_errors.extend(assessment.validation_errors);
            state.llm_used = true;
            state.llm_degraded = false;
        }
        Err(err) => {
            state.status = "UNCERTAIN".to_string();
            state.llm_used = false;
            state.llm_degraded = true;
            state.degraded_reason = format!("invalid_llm_output:{}", take_chars(&err, 160));
            state.reason = "LLM 证据评估输出不合法，无法确认证据充分性".to_string();
            state.requirements.clear();
            state.claims.clear();
            state.conflicts.clear();
            state.unsupported_aspects.clear();
            state.input_missing.clear();
        }
    }

    let final_errors =
        validate_evidence_ids_in_report(&state.claims, &state.conflicts, &allowed_ids);
    if !final_errors.is_empty() {
        state.validation_errors.extend(final_errors);
        state.status = "UNCERTAIN".to_string();
        state.reason = "证据引用校验失败，状态降为 UNCERTAIN".to_string();
    }
    state.timings_ms.insert(
        "total_ms".to_string(),
        started.elapsed().as_secs_f64() * 1000.0,
    );
    state.into_package(context)
}
