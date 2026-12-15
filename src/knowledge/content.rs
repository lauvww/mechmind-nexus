//! Knowledge base API routes (mounted under `/api`).

use std::collections::{BTreeMap, HashMap, HashSet};

use axum::extract::{DefaultBodyLimit, Multipart, Path, Query, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sqlx::{QueryBuilder, Sqlite, SqlitePool, Transaction};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::courses::{
    can_edit_course, ensure_course_editor, ensure_course_visible, get_course_by_uuid, Course,
};
use crate::db::now_iso;
use crate::error::{ApiError, ApiJson, ApiResult};

use super::index;
use super::scope;
use super::{
    content_hash, estimate_tokens, RetrievalScope, DEFAULT_INDEX_VERSION, EMBEDDING_DIM,
    ENCODING_CONFIG_VERSION, GRANULARITY_KNOWLEDGE_POINT, GRANULARITY_KNOWLEDGE_UNIT,
    GRANULARITY_SEMANTIC_SEGMENT, MODEL_NAME, MODEL_VERSION,
};

const MAX_UPLOAD_BYTES: usize = 20 * 1024 * 1024;
const TARGET_CHARS: usize = 400;
const OVERLAP_CHARS: usize = 80;
const MIN_CHUNK_CHARS: usize = 80;
const MAX_CHUNKS_PER_DOC: usize = 20000;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/knowledge/index/status", get(index_status))
        .route("/knowledge/index", post(rebuild_index))
        .route("/knowledge/chunks", get(list_chunks).post(create_chunks))
        .route(
            "/knowledge/chunks/upload",
            post(upload_chunks).layer(DefaultBodyLimit::max(100 * 1024 * 1024)),
        )
        .route(
            "/knowledge/chunks/{chunk_id}",
            get(get_chunk).patch(update_chunk).delete(delete_chunk),
        )
        .route("/knowledge/search", get(search_knowledge))
}

// ---------------------------------------------------------------------------
// Typed payloads
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize)]
struct PointLinkPayload {
    kp_id: i64,
    code: String,
    title: String,
    relation_type: String,
    review_status: String,
}

#[derive(Debug, Clone, Serialize)]
struct ChunkPayload {
    id: i64,
    title: String,
    content: String,
    content_type: String,
    quality_status: String,
    status: String,
    token_count: i64,
    char_count: usize,
    kp_ids: Vec<i64>,
    points: Vec<PointLinkPayload>,
    created_at: String,
    updated_at: String,
}

#[derive(Debug, sqlx::FromRow)]
struct ChunkDb {
    id: i64,
    title: String,
    content: String,
    content_hash: String,
    content_type: String,
    quality_status: String,
    status: String,
    token_count: i64,
    created_at: String,
    updated_at: String,
}

impl ChunkPayload {
    fn from_row(row: &ChunkDb, links: &[PointLinkPayload]) -> Self {
        Self {
            id: row.id,
            title: row.title.clone(),
            content: row.content.clone(),
            content_type: row.content_type.clone(),
            quality_status: row.quality_status.clone(),
            status: row.status.clone(),
            token_count: row.token_count,
            char_count: row.content.chars().count(),
            kp_ids: links.iter().map(|l| l.kp_id).collect(),
            points: links.to_vec(),
            created_at: row.created_at.clone(),
            updated_at: row.updated_at.clone(),
        }
    }
}

#[derive(Debug, Serialize)]
struct ChunkListResponse {
    count: usize,
    chunks: Vec<ChunkPayload>,
}

#[derive(Debug, Serialize)]
struct StoreChunksResponse {
    course_uuid: String,
    kp_ids: Vec<i64>,
    chunks: usize,
    created: usize,
    reused: usize,
    chunk_ids: Vec<i64>,
    items: Vec<ChunkPayload>,
}

#[derive(Debug, Serialize)]
struct ChunkUpdateResponse {
    #[serde(flatten)]
    chunk: ChunkPayload,
    reindex_required: bool,
    evidence_status: String,
}

#[derive(Debug, Serialize)]
struct DeletedResponse {
    deleted: i64,
}

#[derive(Debug, Serialize)]
struct SearchResponse {
    query: String,
    has_evidence: bool,
    evidence_status: String,
    usable: bool,
    evidence_report: Value,
    evidence_ids: Vec<String>,
    count: usize,
    candidates: Vec<super::SearchHit>,
    citations: Vec<super::Citation>,
    context_preview: String,
    retrieval_timings_ms: Value,
    rerank_used: bool,
    rerank_error: String,
    degraded: bool,
    fallback_reason: String,
    search_error: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
struct IndexBrief {
    granularity: String,
    index_version: String,
    content_signature: String,
    status: String,
    total_count: i64,
    built_count: i64,
    updated_at: String,
}

#[derive(Debug, Serialize)]
struct PointStatusPayload {
    kp_id: i64,
    code: String,
    title: String,
    chapter_no: i64,
    chunk_count: i64,
}

#[derive(Debug, Serialize)]
struct IndexStatusResponse {
    course_uuid: String,
    chunk_count: i64,
    token_estimate: i64,
    by_type: BTreeMap<String, i64>,
    points: Vec<PointStatusPayload>,
    knowledge_point_index: Option<IndexBrief>,
    knowledge_unit_index: Option<IndexBrief>,
    semantic_segment_index: Option<IndexBrief>,
    knowledge_engine: Value,
}

#[derive(Debug, Serialize)]
struct RebuildIndexResponse {
    course_uuid: String,
    state: Value,
    report: Value,
    note: String,
}

// ---------------------------------------------------------------------------
// Ingestion text splitting
// ---------------------------------------------------------------------------

fn is_heading_line(line: &str) -> bool {
    let chars: Vec<char> = line.chars().collect();
    let mut i = 0usize;
    while i < chars.len() && chars[i] == '#' && i < 3 {
        i += 1;
    }
    if i == 0 || i > 3 {
        return false;
    }
    if i >= chars.len() || !chars[i].is_whitespace() {
        return false;
    }
    while i < chars.len() && chars[i].is_whitespace() {
        i += 1;
    }
    i < chars.len()
}

fn split_by_heading(text: &str) -> Vec<String> {
    let mut sections: Vec<String> = Vec::new();
    let mut buffer: Vec<&str> = Vec::new();
    for line in text.split('\n') {
        if is_heading_line(line) && !buffer.is_empty() {
            let section = buffer.join("\n").trim().to_string();
            if !section.is_empty() {
                sections.push(section);
            }
            buffer = vec![line];
        } else {
            buffer.push(line);
        }
    }
    if !buffer.is_empty() {
        let section = buffer.join("\n").trim().to_string();
        if !section.is_empty() {
            sections.push(section);
        }
    }
    sections
}

fn split_sentences_for_ingestion(text: &str) -> Vec<String> {
    let chars: Vec<char> = text.chars().collect();
    let mut parts: Vec<String> = Vec::new();
    let mut current = String::new();
    let mut i = 0usize;
    while i < chars.len() {
        let ch = chars[i];
        current.push(ch);
        let mut split_after = false;
        if matches!(ch, '。' | '！' | '？' | '；' | ';' | '\n') {
            split_after = true;
        } else if matches!(ch, '.' | '!' | '?') {
            let mut j = i + 1;
            let mut has_ws = false;
            while j < chars.len() && chars[j].is_whitespace() {
                has_ws = true;
                j += 1;
            }
            if has_ws {
                let piece = current.clone();
                if !piece.is_empty() {
                    parts.push(piece);
                }
                current.clear();
                i = j;
                continue;
            }
        }
        if split_after {
            let mut j = i + 1;
            while j < chars.len() && chars[j].is_whitespace() {
                j += 1;
            }
            if !current.is_empty() {
                parts.push(current.clone());
            }
            current.clear();
            i = j;
            continue;
        }
        i += 1;
    }
    if !current.is_empty() {
        parts.push(current);
    }
    parts
}

fn char_slice(text: &str, start: usize, end: usize) -> String {
    text.chars()
        .skip(start)
        .take(end.saturating_sub(start))
        .collect()
}

fn split_by_sentence(text: &str, target: usize, overlap: usize) -> Vec<String> {
    let cleaned = text.trim();
    if cleaned.is_empty() {
        return Vec::new();
    }
    let cleaned_len = cleaned.chars().count();
    if cleaned_len <= target {
        return vec![cleaned.to_string()];
    }
    let sentences = split_sentences_for_ingestion(cleaned);
    let mut chunks: Vec<String> = Vec::new();
    let mut buffer = String::new();
    for sentence in sentences {
        let buffer_len = buffer.chars().count();
        let sentence_len = sentence.chars().count();
        if buffer_len + sentence_len <= target {
            buffer.push_str(&sentence);
            continue;
        }
        if !buffer.trim().is_empty() {
            chunks.push(buffer.trim().to_string());
            let buffer_chars: Vec<char> = buffer.chars().collect();
            let tail: String = if overlap > 0 && buffer_chars.len() > overlap {
                buffer_chars[buffer_chars.len() - overlap..]
                    .iter()
                    .collect()
            } else if overlap > 0 {
                buffer.clone()
            } else {
                String::new()
            };
            buffer = format!("{tail}{sentence}");
        } else {
            let step = target.saturating_sub(overlap).max(1);
            let mut start = 0usize;
            let total = sentence.chars().count();
            while start < total {
                let end = (start + target).min(total);
                let part = char_slice(&sentence, start, end).trim().to_string();
                if !part.is_empty() {
                    chunks.push(part);
                }
                if end >= total {
                    break;
                }
                start += step;
            }
            buffer.clear();
        }
    }
    if !buffer.trim().is_empty() {
        chunks.push(buffer.trim().to_string());
    }
    chunks.into_iter().filter(|c| !c.is_empty()).collect()
}

fn merge_short_chunks(chunks: Vec<String>, min_chars: usize, target_chars: usize) -> Vec<String> {
    if chunks.is_empty() {
        return Vec::new();
    }
    let mut merged: Vec<String> = Vec::new();
    let mut pending = String::new();
    for chunk in chunks {
        let text = if pending.is_empty() {
            chunk
        } else {
            format!("{pending}\n{chunk}")
        };
        if text.chars().count() < min_chars {
            pending = text;
            continue;
        }
        merged.push(text);
        pending.clear();
    }
    if !pending.is_empty() {
        if let Some(last) = merged.last_mut() {
            if last.chars().count() + pending.chars().count() + 1 <= target_chars {
                last.push('\n');
                last.push_str(&pending);
            } else {
                merged.push(pending);
            }
        } else {
            merged.push(pending);
        }
    }
    merged
        .into_iter()
        .filter(|c| !c.trim().is_empty())
        .collect()
}

fn split_text(text: &str) -> Vec<String> {
    let cleaned = text.replace("\r\n", "\n");
    let cleaned = cleaned.trim();
    if cleaned.is_empty() {
        return Vec::new();
    }
    let sections = split_by_heading(cleaned);
    let chunks = if sections.len() > 1 {
        let mut result: Vec<String> = Vec::new();
        for section in sections {
            if section.chars().count() <= TARGET_CHARS {
                result.push(section);
            } else {
                result.extend(split_by_sentence(&section, TARGET_CHARS, OVERLAP_CHARS));
            }
        }
        result
    } else {
        split_by_sentence(cleaned, TARGET_CHARS, OVERLAP_CHARS)
    };
    let mut merged = merge_short_chunks(
        chunks.into_iter().filter(|c| !c.is_empty()).collect(),
        MIN_CHUNK_CHARS,
        TARGET_CHARS,
    );
    if merged.len() > MAX_CHUNKS_PER_DOC {
        tracing::warn!("导入文本超过分块上限 {}，已截断", MAX_CHUNKS_PER_DOC);
        merged.truncate(MAX_CHUNKS_PER_DOC);
    }
    merged
}

fn pick_title(chunk_text: &str, fallback: &str, index: usize) -> String {
    for line in chunk_text.split('\n') {
        let stripped = line.trim();
        if stripped.is_empty() {
            continue;
        }
        let chars: Vec<char> = stripped.chars().collect();
        let mut i = 0usize;
        while i < chars.len() && chars[i] == '#' && i < 6 {
            i += 1;
        }
        while i < chars.len() && chars[i].is_whitespace() {
            i += 1;
        }
        let heading: String = chars[i..].iter().collect();
        let heading = heading.trim();
        if !heading.is_empty() {
            return heading.chars().take(120).collect();
        }
    }
    let fallback = fallback.trim();
    if fallback.is_empty() {
        format!("知识内容 {index}")
    } else {
        fallback.chars().take(120).collect()
    }
}

// ---------------------------------------------------------------------------
// Shared DB helpers
// ---------------------------------------------------------------------------

async fn fetch_chunk(pool: &SqlitePool, chunk_id: i64) -> ApiResult<Option<ChunkDb>> {
    let row: Option<ChunkDb> = sqlx::query_as(
        "SELECT id, title, content, content_hash, content_type, quality_status, status, token_count, created_at, updated_at \
         FROM knowledge_chunks WHERE id = ?",
    )
    .bind(chunk_id)
    .fetch_optional(pool)
    .await?;
    Ok(row)
}

async fn fetch_chunk_tx(
    tx: &mut Transaction<'_, Sqlite>,
    chunk_id: i64,
) -> ApiResult<Option<ChunkDb>> {
    let row: Option<ChunkDb> = sqlx::query_as(
        "SELECT id, title, content, content_hash, content_type, quality_status, status, token_count, created_at, updated_at \
         FROM knowledge_chunks WHERE id = ?",
    )
    .bind(chunk_id)
    .fetch_optional(&mut **tx)
    .await?;
    Ok(row)
}

async fn links_for(
    pool: &SqlitePool,
    chunk_ids: &[i64],
) -> ApiResult<HashMap<i64, Vec<PointLinkPayload>>> {
    let mut result: HashMap<i64, Vec<PointLinkPayload>> = HashMap::new();
    if chunk_ids.is_empty() {
        return Ok(result);
    }
    let unique: Vec<i64> = {
        let mut set: HashSet<i64> = chunk_ids.iter().copied().collect();
        let mut v: Vec<i64> = set.drain().collect();
        v.sort_unstable();
        v
    };
    let mut qb = QueryBuilder::<Sqlite>::new(
        "SELECT ckp.chunk_id, kp.id, kp.code, kp.title, ckp.relation_type, ckp.review_status \
         FROM chunk_knowledge_points ckp JOIN knowledge_points kp ON kp.id = ckp.kp_id \
         WHERE ckp.chunk_id IN (",
    );
    {
        let mut sep = qb.separated(", ");
        for id in &unique {
            sep.push_bind(*id);
        }
    }
    qb.push(") ORDER BY ckp.chunk_id, ckp.order_index, ckp.id");
    let rows: Vec<(i64, i64, String, String, String, String)> =
        qb.build_query_as().fetch_all(pool).await?;
    for (chunk_id, kp_id, code, title, relation_type, review_status) in rows {
        result.entry(chunk_id).or_default().push(PointLinkPayload {
            kp_id,
            code,
            title,
            relation_type,
            review_status,
        });
    }
    Ok(result)
}

async fn course_by_id(pool: &SqlitePool, course_id: i64) -> ApiResult<Option<Course>> {
    let row: Option<Course> = sqlx::query_as(
        "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?",
    )
    .bind(course_id)
    .fetch_optional(pool)
    .await?;
    Ok(row)
}

async fn validate_kp_ids_for_course(
    pool: &SqlitePool,
    course_id: i64,
    kp_ids: &[i64],
) -> ApiResult<Vec<i64>> {
    let mut unique: Vec<i64> = Vec::new();
    for id in kp_ids {
        if !unique.contains(id) {
            unique.push(*id);
        }
    }
    if unique.is_empty() {
        return Err(ApiError::unprocessable("请至少选择一个知识点"));
    }
    let mut found: HashMap<i64, i64> = HashMap::new();
    for id in &unique {
        let row: Option<(i64, i64)> =
            sqlx::query_as("SELECT id, course_id FROM knowledge_points WHERE id = ?")
                .bind(id)
                .fetch_optional(pool)
                .await?;
        if let Some((kp_id, course)) = row {
            found.insert(kp_id, course);
        }
    }
    let missing: Vec<i64> = unique
        .iter()
        .copied()
        .filter(|id| !found.contains_key(id))
        .collect();
    if !missing.is_empty() {
        return Err(ApiError::not_found(format!("知识点不存在：{:?}", missing)));
    }
    let foreign: Vec<i64> = unique
        .iter()
        .copied()
        .filter(|id| found.get(id).copied() != Some(course_id))
        .collect();
    if !foreign.is_empty() {
        return Err(ApiError::unprocessable(format!(
            "知识点不属于该课程：{:?}",
            foreign
        )));
    }
    Ok(unique)
}

async fn validate_kp_ids_editable(
    pool: &SqlitePool,
    user: &AuthUser,
    kp_ids: &[i64],
) -> ApiResult<Vec<i64>> {
    let mut unique: Vec<i64> = Vec::new();
    for id in kp_ids {
        if !unique.contains(id) {
            unique.push(*id);
        }
    }
    if unique.is_empty() {
        return Err(ApiError::unprocessable("请至少选择一个知识点"));
    }
    for kp_id in &unique {
        let row: Option<(i64, i64)> =
            sqlx::query_as("SELECT id, course_id FROM knowledge_points WHERE id = ?")
                .bind(kp_id)
                .fetch_optional(pool)
                .await?;
        let Some((_, course_id)) = row else {
            return Err(ApiError::unprocessable(format!("知识点不存在：{}", kp_id)));
        };
        let Some(course) = course_by_id(pool, course_id).await? else {
            return Err(ApiError::unprocessable(format!(
                "知识点 {} 的课程不存在",
                kp_id
            )));
        };
        if !can_edit_course(pool, user, &course).await? {
            return Err(ApiError::forbidden(format!(
                "不能关联到无权编辑的课程：{}",
                course.name
            )));
        }
    }
    Ok(unique)
}

async fn ensure_chunk_edit_allowed(
    pool: &SqlitePool,
    user: &AuthUser,
    links: &[PointLinkPayload],
) -> ApiResult<()> {
    if user.is_admin() {
        return Ok(());
    }
    if links.is_empty() {
        return Err(ApiError::forbidden("无权编辑无关联知识点的内容"));
    }
    let mut course_ids: Vec<i64> = Vec::new();
    for link in links {
        let row: Option<(i64,)> =
            sqlx::query_as("SELECT course_id FROM knowledge_points WHERE id = ?")
                .bind(link.kp_id)
                .fetch_optional(pool)
                .await?;
        if let Some((course_id,)) = row {
            if !course_ids.contains(&course_id) {
                course_ids.push(course_id);
            }
        }
    }
    if course_ids.is_empty() {
        return Err(ApiError::conflict("该内容没有关联知识点，无法判定权限"));
    }
    for course_id in course_ids {
        let Some(course) = course_by_id(pool, course_id).await? else {
            return Err(ApiError::conflict("关联的课程已不存在"));
        };
        if !can_edit_course(pool, user, &course).await? {
            return Err(ApiError::forbidden("无权维护该知识内容"));
        }
    }
    Ok(())
}

async fn mark_vectors_stale_tx(
    tx: &mut Transaction<'_, Sqlite>,
    chunk_ids: &HashSet<i64>,
    kp_ids: &HashSet<i64>,
    now: &str,
) -> ApiResult<()> {
    for chunk_id in chunk_ids {
        sqlx::query("DELETE FROM chunk_vectors WHERE chunk_id = ?")
            .bind(chunk_id)
            .execute(&mut **tx)
            .await?;
        sqlx::query("DELETE FROM semantic_segments WHERE chunk_id = ?")
            .bind(chunk_id)
            .execute(&mut **tx)
            .await?;
    }
    for kp_id in kp_ids {
        sqlx::query("DELETE FROM knowledge_point_vectors WHERE kp_id = ?")
            .bind(kp_id)
            .execute(&mut **tx)
            .await?;
    }
    sqlx::query("UPDATE index_state SET status = 'stale', updated_at = ? WHERE status <> 'stale'")
        .bind(now)
        .execute(&mut **tx)
        .await?;
    Ok(())
}

async fn store_chunks(
    state: &AppState,
    course: &Course,
    kp_ids: &[i64],
    title: &str,
    text: &str,
    content_type: &str,
) -> ApiResult<StoreChunksResponse> {
    if text.trim().is_empty() {
        return Err(ApiError::unprocessable("知识正文不能为空"));
    }
    let valid_ids = validate_kp_ids_for_course(&state.db, course.id, kp_ids).await?;
    if !matches!(content_type, "text" | "formula" | "example" | "reference") {
        return Err(ApiError::unprocessable("content_type 无效"));
    }
    let pieces = split_text(text);
    if pieces.is_empty() {
        return Err(ApiError::unprocessable("未能从文本中提取知识内容"));
    }
    let digests: Vec<String> = pieces.iter().map(|p| content_hash(p)).collect();

    // Reject dedup hits against draft/pending/rejected historical content.
    {
        let unique_digests: HashSet<String> = digests.iter().cloned().collect();
        let digest_list: Vec<String> = unique_digests.into_iter().collect();
        let mut blocked: Vec<i64> = Vec::new();
        for group in digest_list.chunks(400) {
            let mut qb = QueryBuilder::<Sqlite>::new(
                "SELECT id, status, quality_status FROM knowledge_chunks WHERE content_hash IN (",
            );
            {
                let mut sep = qb.separated(", ");
                for digest in group {
                    sep.push_bind(digest.clone());
                }
            }
            qb.push(")");
            let rows: Vec<(i64, String, String)> = qb.build_query_as().fetch_all(&state.db).await?;
            for (id, status, quality) in rows {
                if status != "published" || quality != "approved" {
                    blocked.push(id);
                }
            }
        }
        if !blocked.is_empty() {
            blocked.sort_unstable();
            let shown: Vec<String> = blocked.iter().take(5).map(|id| format!("#{id}")).collect();
            return Err(ApiError::conflict(format!(
                "相同正文已存在于待审/草稿/驳回内容（内容 {}），请先发布或删除这些内容后再上传",
                shown.join("、")
            )));
        }
    }

    let now = now_iso();
    let mut tx = state.db.begin().await?;
    let mut created = 0usize;
    let mut reused = 0usize;
    let mut chunk_ids: Vec<i64> = Vec::new();
    let mut touched_chunks: HashSet<i64> = HashSet::new();
    let affected_kps: HashSet<i64> = valid_ids.iter().copied().collect();

    let mut existing_core_by_chunk: HashMap<i64, bool> = HashMap::new();
    for (index, piece) in pieces.iter().enumerate() {
        let idx = index + 1;
        let digest = &digests[index];
        let existing_id: Option<i64> = sqlx::query_scalar(
            "SELECT id FROM knowledge_chunks WHERE content_hash = ? ORDER BY id LIMIT 1",
        )
        .bind(digest)
        .fetch_optional(&mut *tx)
        .await?;
        let mut reused_chunk = false;
        let chunk_id = if let Some(existing_id) = existing_id {
            reused_chunk = true;
            existing_id
        } else {
            let chunk_title = pick_title(piece, title, idx);
            let token_count = estimate_tokens(piece);
            let res = sqlx::query(
                "INSERT INTO knowledge_chunks(title, content, content_hash, content_type, quality_status, status, token_count, created_at, updated_at) \
                 VALUES (?, ?, ?, ?, 'approved', 'published', ?, ?, ?)",
            )
            .bind(&chunk_title)
            .bind(piece)
            .bind(digest)
            .bind(content_type)
            .bind(token_count)
            .bind(&now)
            .bind(&now)
            .execute(&mut *tx)
            .await
            .map_err(|e| {
                if e.to_string().contains("UNIQUE") {
                    ApiError::conflict("知识正文哈希冲突")
                } else {
                    ApiError::from(e)
                }
            })?;
            created += 1;
            res.last_insert_rowid()
        };
        chunk_ids.push(chunk_id);
        touched_chunks.insert(chunk_id);
        let has_core = if let Some(flag) = existing_core_by_chunk.get(&chunk_id) {
            *flag
        } else {
            let count: i64 = sqlx::query_scalar(
                "SELECT COUNT(*) FROM chunk_knowledge_points WHERE chunk_id = ? AND kp_id IN (SELECT id FROM knowledge_points WHERE course_id = ?) AND relation_type = 'core'",
            )
            .bind(chunk_id)
            .bind(course.id)
            .fetch_one(&mut *tx)
            .await?;
            existing_core_by_chunk.insert(chunk_id, count > 0);
            count > 0
        };
        for kp_id in &valid_ids {
            let exists: Option<i64> = sqlx::query_scalar(
                "SELECT id FROM chunk_knowledge_points WHERE chunk_id = ? AND kp_id = ?",
            )
            .bind(chunk_id)
            .bind(kp_id)
            .fetch_optional(&mut *tx)
            .await?;
            if exists.is_none() {
                reused_chunk = true;
                let relation_type = if !has_core && *kp_id == valid_ids[0] {
                    "core"
                } else if has_core {
                    "supplementary"
                } else {
                    "supplementary"
                };
                sqlx::query(
                    "INSERT INTO chunk_knowledge_points(chunk_id, kp_id, relation_type, review_status, order_index, created_at) \
                     VALUES (?, ?, ?, 'approved', ?, ?)",
                )
                .bind(chunk_id)
                .bind(kp_id)
                .bind(relation_type)
                .bind(idx as i64)
                .bind(&now)
                .execute(&mut *tx)
                .await?;
            }
        }
        if reused_chunk {
            reused += 1;
        }
    }

    mark_vectors_stale_tx(&mut tx, &touched_chunks, &affected_kps, &now).await?;
    tx.commit().await?;
    state.knowledge.invalidate();

    let unique_ids: Vec<i64> = {
        let mut set: HashSet<i64> = chunk_ids.iter().copied().collect();
        let mut v: Vec<i64> = set.drain().collect();
        v.sort_unstable();
        v
    };
    let links = links_for(&state.db, &unique_ids).await?;
    let mut items: Vec<ChunkPayload> = Vec::new();
    for id in &unique_ids {
        if let Some(row) = fetch_chunk(&state.db, *id).await? {
            let chunk_links = links.get(id).cloned().unwrap_or_default();
            items.push(ChunkPayload::from_row(&row, &chunk_links));
        }
    }
    Ok(StoreChunksResponse {
        course_uuid: course.course_uuid.clone(),
        kp_ids: valid_ids,
        chunks: pieces.len(),
        created,
        reused,
        chunk_ids,
        items,
    })
}

// ---------------------------------------------------------------------------
// Chunk endpoints
// ---------------------------------------------------------------------------

#[derive(Debug, Deserialize)]
struct ChunkCreate {
    course_uuid: String,
    kp_ids: Vec<i64>,
    #[serde(default)]
    title: String,
    text: String,
    #[serde(default = "default_content_type")]
    content_type: String,
}

fn default_content_type() -> String {
    "text".to_string()
}

async fn create_chunks(
    State(state): State<AppState>,
    user: AuthUser,
    ApiJson(payload): ApiJson<ChunkCreate>,
) -> ApiResult<Json<StoreChunksResponse>> {
    let course = ensure_course_editor(&state.db, &user, payload.course_uuid.trim()).await?;
    if payload.kp_ids.is_empty() {
        return Err(ApiError::unprocessable("请至少选择一个知识点"));
    }
    if payload.text.trim().is_empty() {
        return Err(ApiError::unprocessable("知识正文不能为空"));
    }
    let response = store_chunks(
        &state,
        &course,
        &payload.kp_ids,
        &payload.title,
        &payload.text,
        &payload.content_type,
    )
    .await?;
    Ok(Json(response))
}

#[derive(Debug, Deserialize)]
struct ChunkListQuery {
    course_uuid: String,
    kp_id: Option<i64>,
    limit: Option<i64>,
}

async fn list_chunks(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<ChunkListQuery>,
) -> ApiResult<Json<ChunkListResponse>> {
    let course = get_course_by_uuid(&state.db, params.course_uuid.trim()).await?;
    ensure_course_visible(&state.db, &user, &course).await?;
    if let Some(kp_id) = params.kp_id {
        let row: Option<(i64, i64)> =
            sqlx::query_as("SELECT id, course_id FROM knowledge_points WHERE id = ?")
                .bind(kp_id)
                .fetch_optional(&state.db)
                .await?;
        let Some((_, course_id)) = row else {
            return Err(ApiError::unprocessable("知识点不存在或不属于该课程"));
        };
        if course_id != course.id {
            return Err(ApiError::unprocessable("知识点不存在或不属于该课程"));
        }
    }
    if user.role == "student" {
        if course.status != "published" {
            return Err(ApiError::not_found("课程不存在"));
        }
        if let Some(kp_id) = params.kp_id {
            let point_status: Option<String> =
                sqlx::query_scalar("SELECT status FROM knowledge_points WHERE id = ?")
                    .bind(kp_id)
                    .fetch_optional(&state.db)
                    .await?;
            if point_status.as_deref() != Some("published") {
                return Err(ApiError::unprocessable("知识点不存在或不属于该课程"));
            }
        }
    }
    let visible = scope::visible_scope(
        &state.db,
        &RetrievalScope::for_course(course.course_uuid.clone()),
    )
    .await?;
    let mut chunk_ids: Vec<i64> = if let Some(kp_id) = params.kp_id {
        let filtered: HashSet<i64> = visible
            .links
            .iter()
            .filter(|link| link.kp_id == kp_id)
            .map(|link| link.chunk_id)
            .collect();
        visible.chunk_ids.intersection(&filtered).copied().collect()
    } else {
        visible.chunk_ids.iter().copied().collect()
    };
    chunk_ids.sort_unstable();
    let limit = params.limit.unwrap_or(50).clamp(1, 200) as usize;
    chunk_ids.truncate(limit);
    let links = links_for(&state.db, &chunk_ids).await?;
    let mut chunks: Vec<ChunkPayload> = Vec::new();
    for id in &chunk_ids {
        if let Some(row) = fetch_chunk(&state.db, *id).await? {
            let chunk_links = links.get(id).cloned().unwrap_or_default();
            chunks.push(ChunkPayload::from_row(&row, &chunk_links));
        }
    }
    Ok(Json(ChunkListResponse {
        count: chunks.len(),
        chunks,
    }))
}

async fn get_chunk(
    State(state): State<AppState>,
    user: AuthUser,
    Path(chunk_id): Path<i64>,
) -> ApiResult<Json<ChunkPayload>> {
    let Some(row) = fetch_chunk(&state.db, chunk_id).await? else {
        return Err(ApiError::not_found("知识内容不存在"));
    };
    let links_map = links_for(&state.db, &[chunk_id]).await?;
    let links = links_map.get(&chunk_id).cloned().unwrap_or_default();
    if links.is_empty() {
        if !user.is_admin() {
            return Err(ApiError::not_found("知识内容不存在"));
        }
    } else if !user.is_admin() {
        let mut allowed = false;
        for link in &links {
            let point: Option<(i64, i64, String)> =
                sqlx::query_as("SELECT id, course_id, status FROM knowledge_points WHERE id = ?")
                    .bind(link.kp_id)
                    .fetch_optional(&state.db)
                    .await?;
            let Some((_, course_id, point_status)) = point else {
                continue;
            };
            let Some(course) = course_by_id(&state.db, course_id).await? else {
                continue;
            };
            if can_edit_course(&state.db, &user, &course).await? {
                allowed = true;
                break;
            }
            if row.status == "published"
                && row.quality_status == "approved"
                && point_status == "published"
                && course.status == "published"
            {
                allowed = true;
                break;
            }
        }
        if !allowed {
            return Err(ApiError::not_found("知识内容不存在"));
        }
    }
    Ok(Json(ChunkPayload::from_row(&row, &links)))
}

// ---------------------------------------------------------------------------
// Upload endpoint
// ---------------------------------------------------------------------------

fn allowed_upload_mime(mime: &str) -> bool {
    let normalized = mime
        .split(';')
        .next()
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    matches!(
        normalized.as_str(),
        "" | "text/plain" | "text/markdown" | "text/x-markdown" | "application/octet-stream"
    )
}

async fn upload_chunks(
    State(state): State<AppState>,
    user: AuthUser,
    mut multipart: Multipart,
) -> ApiResult<Json<StoreChunksResponse>> {
    let mut course_uuid = String::new();
    let mut kp_ids_text = String::new();
    let mut title = String::new();
    let mut filename = String::new();
    let mut mime = String::new();
    let mut bytes: Option<Vec<u8>> = None;

    while let Some(field) = multipart
        .next_field()
        .await
        .map_err(|e| ApiError::bad_request(format!("上传表单无效：{e}")))?
    {
        let name = field.name().unwrap_or("").to_string();
        match name.as_str() {
            "course_uuid" => {
                course_uuid = field
                    .text()
                    .await
                    .map_err(|e| ApiError::bad_request(format!("读取 course_uuid 失败：{e}")))?;
            }
            "kp_ids" => {
                kp_ids_text = field
                    .text()
                    .await
                    .map_err(|e| ApiError::bad_request(format!("读取 kp_ids 失败：{e}")))?;
            }
            "title" => {
                title = field
                    .text()
                    .await
                    .map_err(|e| ApiError::bad_request(format!("读取 title 失败：{e}")))?;
            }
            "file" => {
                filename = field.file_name().unwrap_or("").to_string();
                mime = field.content_type().unwrap_or("").to_string();
                let data = field
                    .bytes()
                    .await
                    .map_err(|e| ApiError::bad_request(format!("读取上传文件失败：{e}")))?;
                if data.len() > MAX_UPLOAD_BYTES {
                    return Err(ApiError::new(
                        axum::http::StatusCode::PAYLOAD_TOO_LARGE,
                        "file_too_large",
                        "文件超过 20MB 限制",
                    ));
                }
                bytes = Some(data.to_vec());
            }
            _ => {
                let _ = field.bytes().await;
            }
        }
    }

    let course = ensure_course_editor(&state.db, &user, course_uuid.trim()).await?;
    let Some(raw) = bytes else {
        return Err(ApiError::unprocessable("缺少上传文件"));
    };
    if raw.is_empty() {
        return Err(ApiError::unprocessable("上传文件为空"));
    }
    let lower = filename.to_ascii_lowercase();
    if lower.ends_with(".pdf") {
        return Err(ApiError::unprocessable(
            "PDF 请先转成 Markdown 或纯文本再上传（PDF 的页眉页脚与 OCR 噪声会污染知识库）",
        ));
    }
    if !(lower.ends_with(".md") || lower.ends_with(".txt")) {
        return Err(ApiError::unprocessable("只支持 .md / .txt 文件"));
    }
    if !allowed_upload_mime(&mime) {
        return Err(ApiError::unprocessable(format!(
            "文件类型不支持：{}（教材入库只接受 .md / .txt 纯文本）",
            mime.split(';').next().unwrap_or("").trim()
        )));
    }
    let decoded = String::from_utf8(raw)
        .map_err(|_| ApiError::unprocessable("文件编码无法识别，请另存为 UTF-8 纯文本"))?;
    let text = decoded.trim_start_matches('\u{feff}').trim().to_string();
    if text.is_empty() {
        return Err(ApiError::unprocessable("未能从文件中提取到文本"));
    }
    let mut kp_ids: Vec<i64> = Vec::new();
    for part in kp_ids_text.split(',') {
        let trimmed = part.trim();
        if trimmed.is_empty() {
            continue;
        }
        let id = trimmed
            .parse::<i64>()
            .map_err(|_| ApiError::unprocessable("kp_ids 必须是逗号分隔的整数"))?;
        kp_ids.push(id);
    }
    if kp_ids.is_empty() {
        return Err(ApiError::unprocessable("请至少选择一个知识点"));
    }
    let resolved_title = if title.trim().is_empty() {
        filename.clone()
    } else {
        title.clone()
    };
    let response = store_chunks(&state, &course, &kp_ids, &resolved_title, &text, "text").await?;
    Ok(Json(response))
}

// ---------------------------------------------------------------------------
// Chunk update / delete
// ---------------------------------------------------------------------------

#[derive(Debug, Deserialize)]
struct ChunkUpdate {
    #[serde(default)]
    title: Option<Option<String>>,
    #[serde(default)]
    content: Option<Option<String>>,
    #[serde(default)]
    content_type: Option<Option<String>>,
    #[serde(default)]
    quality_status: Option<Option<String>>,
    #[serde(default)]
    status: Option<Option<String>>,
    #[serde(default)]
    relation_type: Option<String>,
    #[serde(default)]
    kp_ids: Option<Vec<i64>>,
}

async fn update_chunk(
    State(state): State<AppState>,
    user: AuthUser,
    Path(chunk_id): Path<i64>,
    ApiJson(payload): ApiJson<ChunkUpdate>,
) -> ApiResult<Json<ChunkUpdateResponse>> {
    let Some(_existing) = fetch_chunk(&state.db, chunk_id).await? else {
        return Err(ApiError::not_found("知识内容不存在"));
    };
    let old_links_map = links_for(&state.db, &[chunk_id]).await?;
    let old_links = old_links_map.get(&chunk_id).cloned().unwrap_or_default();
    ensure_chunk_edit_allowed(&state.db, &user, &old_links).await?;

    let mut new_title: Option<String> = None;
    let mut new_content: Option<String> = None;
    let mut new_content_type: Option<String> = None;
    let mut new_quality_status: Option<String> = None;
    let mut new_status: Option<String> = None;

    if let Some(value) = payload.title {
        let Some(value) = value else {
            return Err(ApiError::unprocessable("title 不能为空"));
        };
        new_title = Some(value);
    }
    if let Some(value) = payload.content {
        let Some(value) = value else {
            return Err(ApiError::unprocessable("content 不能为空"));
        };
        if value.trim().is_empty() {
            return Err(ApiError::unprocessable("知识正文不能为空"));
        }
        new_content = Some(value);
    }
    if let Some(value) = payload.content_type {
        let Some(value) = value else {
            return Err(ApiError::unprocessable("content_type 不能为空"));
        };
        if !matches!(value.as_str(), "text" | "formula" | "example" | "reference") {
            return Err(ApiError::unprocessable("content_type 无效"));
        }
        new_content_type = Some(value);
    }
    if let Some(value) = payload.quality_status {
        let Some(value) = value else {
            return Err(ApiError::unprocessable("quality_status 不能为空"));
        };
        if !matches!(value.as_str(), "pending" | "approved" | "rejected") {
            return Err(ApiError::unprocessable("quality_status 无效"));
        }
        new_quality_status = Some(value);
    }
    if let Some(value) = payload.status {
        let Some(value) = value else {
            return Err(ApiError::unprocessable("status 不能为空"));
        };
        if !matches!(value.as_str(), "draft" | "published" | "archived") {
            return Err(ApiError::unprocessable("status 无效"));
        }
        new_status = Some(value);
    }
    if let Some(relation_type) = payload.relation_type.as_deref() {
        if !matches!(relation_type, "core" | "supplementary" | "reference") {
            return Err(ApiError::unprocessable("relation_type 无效"));
        }
    }
    if let Some(kp_ids) = payload.kp_ids.as_deref() {
        if kp_ids.is_empty() {
            return Err(ApiError::unprocessable("请至少选择一个知识点"));
        }
    }
    let validated_new_kp_ids = if let Some(kp_ids) = payload.kp_ids.as_deref() {
        Some(validate_kp_ids_editable(&state.db, &user, kp_ids).await?)
    } else {
        None
    };

    let now = now_iso();
    let mut tx = state.db.begin().await?;
    let Some(current) = fetch_chunk_tx(&mut tx, chunk_id).await? else {
        return Err(ApiError::not_found("知识内容不存在"));
    };
    let mut content_hash_value = current.content_hash.clone();
    let mut token_count = current.token_count;
    if let Some(content) = &new_content {
        if content != &current.content {
            let digest = content_hash(content);
            let dup: Option<i64> = sqlx::query_scalar(
                "SELECT id FROM knowledge_chunks WHERE content_hash = ? AND id <> ? LIMIT 1",
            )
            .bind(&digest)
            .bind(chunk_id)
            .fetch_optional(&mut *tx)
            .await?;
            if let Some(dup_id) = dup {
                return Err(ApiError::conflict(format!(
                    "相同正文已存在（内容 #{dup_id}），请直接关联知识点而不是复制内容"
                )));
            }
            content_hash_value = digest;
            token_count = estimate_tokens(content);
        }
    }

    if let Some(title) = &new_title {
        sqlx::query("UPDATE knowledge_chunks SET title = ? WHERE id = ?")
            .bind(title)
            .bind(chunk_id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(content) = &new_content {
        sqlx::query("UPDATE knowledge_chunks SET content = ?, content_hash = ?, token_count = ? WHERE id = ?")
            .bind(content)
            .bind(&content_hash_value)
            .bind(token_count)
            .bind(chunk_id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(content_type) = &new_content_type {
        sqlx::query("UPDATE knowledge_chunks SET content_type = ? WHERE id = ?")
            .bind(content_type)
            .bind(chunk_id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(quality_status) = &new_quality_status {
        sqlx::query("UPDATE knowledge_chunks SET quality_status = ? WHERE id = ?")
            .bind(quality_status)
            .bind(chunk_id)
            .execute(&mut *tx)
            .await?;
    }
    if let Some(status) = &new_status {
        sqlx::query("UPDATE knowledge_chunks SET status = ? WHERE id = ?")
            .bind(status)
            .bind(chunk_id)
            .execute(&mut *tx)
            .await?;
    }

    let mut affected_kps: HashSet<i64> = old_links.iter().map(|l| l.kp_id).collect();
    if let Some(wanted) = validated_new_kp_ids {
        let existing_links: Vec<(i64, String)> = sqlx::query_as(
            "SELECT kp_id, relation_type FROM chunk_knowledge_points WHERE chunk_id = ? ORDER BY id",
        )
        .bind(chunk_id)
        .fetch_all(&mut *tx)
        .await?;
        let existing_ids: HashSet<i64> = existing_links.iter().map(|(kp, _)| *kp).collect();
        let wanted_set: HashSet<i64> = wanted.iter().copied().collect();
        for (kp_id, _) in &existing_links {
            if !wanted_set.contains(kp_id) {
                sqlx::query("DELETE FROM chunk_knowledge_points WHERE chunk_id = ? AND kp_id = ?")
                    .bind(chunk_id)
                    .bind(kp_id)
                    .execute(&mut *tx)
                    .await?;
            }
        }
        let old_core_ids: HashSet<i64> = existing_links
            .iter()
            .filter(|(_, rel)| rel == "core")
            .map(|(kp, _)| *kp)
            .collect();
        let mut kept_core: HashSet<i64> = old_core_ids.intersection(&wanted_set).copied().collect();
        let requested = payload.relation_type.as_deref();
        let mut next_order: HashMap<i64, i64> = HashMap::new();
        for kp_id in &wanted {
            if !existing_ids.contains(kp_id) {
                let max_order: Option<i64> = sqlx::query_scalar(
                    "SELECT MAX(order_index) FROM chunk_knowledge_points WHERE kp_id = ?",
                )
                .bind(kp_id)
                .fetch_one(&mut *tx)
                .await?;
                next_order.insert(*kp_id, max_order.unwrap_or(0) + 1);
            }
        }
        for kp_id in &wanted {
            if existing_ids.contains(kp_id) {
                if let Some(rel) = requested {
                    if kept_core.contains(kp_id) {
                        sqlx::query(
                            "UPDATE chunk_knowledge_points SET relation_type = ? WHERE chunk_id = ? AND kp_id = ?",
                        )
                        .bind(rel)
                        .bind(chunk_id)
                        .bind(kp_id)
                        .execute(&mut *tx)
                        .await?;
                    }
                }
                continue;
            }
            let relation_type = if let Some(rel) = requested {
                rel.to_string()
            } else if !kept_core.is_empty() {
                "supplementary".to_string()
            } else {
                kept_core.insert(*kp_id);
                "core".to_string()
            };
            let order_index = next_order.get(kp_id).copied().unwrap_or(chunk_id);
            sqlx::query(
                "INSERT INTO chunk_knowledge_points(chunk_id, kp_id, relation_type, review_status, order_index, created_at) \
                 VALUES (?, ?, ?, 'approved', ?, ?)",
            )
            .bind(chunk_id)
            .bind(kp_id)
            .bind(&relation_type)
            .bind(order_index)
            .bind(&now)
            .execute(&mut *tx)
            .await?;
        }
        affected_kps.extend(wanted.iter().copied());
    }

    sqlx::query("UPDATE knowledge_chunks SET updated_at = ? WHERE id = ?")
        .bind(&now)
        .bind(chunk_id)
        .execute(&mut *tx)
        .await?;
    let touched: HashSet<i64> = std::iter::once(chunk_id).collect();
    mark_vectors_stale_tx(&mut tx, &touched, &affected_kps, &now).await?;
    tx.commit().await?;
    state.knowledge.invalidate();

    let updated = fetch_chunk(&state.db, chunk_id)
        .await?
        .ok_or_else(|| ApiError::not_found("知识内容不存在"))?;
    let fresh_links = links_for(&state.db, &[chunk_id])
        .await?
        .get(&chunk_id)
        .cloned()
        .unwrap_or_default();
    Ok(Json(ChunkUpdateResponse {
        chunk: ChunkPayload::from_row(&updated, &fresh_links),
        reindex_required: true,
        evidence_status: "UNCERTAIN".to_string(),
    }))
}

async fn delete_chunk(
    State(state): State<AppState>,
    user: AuthUser,
    Path(chunk_id): Path<i64>,
) -> ApiResult<Json<DeletedResponse>> {
    let Some(_row) = fetch_chunk(&state.db, chunk_id).await? else {
        return Err(ApiError::not_found("知识内容不存在"));
    };
    let links = links_for(&state.db, &[chunk_id])
        .await?
        .get(&chunk_id)
        .cloned()
        .unwrap_or_default();
    ensure_chunk_edit_allowed(&state.db, &user, &links).await?;
    let affected_kps: HashSet<i64> = links.iter().map(|l| l.kp_id).collect();
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    let touched: HashSet<i64> = std::iter::once(chunk_id).collect();
    mark_vectors_stale_tx(&mut tx, &touched, &affected_kps, &now).await?;
    sqlx::query("DELETE FROM knowledge_chunks WHERE id = ?")
        .bind(chunk_id)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    state.knowledge.invalidate();
    Ok(Json(DeletedResponse { deleted: chunk_id }))
}

// ---------------------------------------------------------------------------
// Search endpoint
// ---------------------------------------------------------------------------

#[derive(Debug, Deserialize)]
struct SearchQuery {
    course_uuid: String,
    q: String,
    kp_id: Option<i64>,
    top_k: Option<i64>,
}

async fn search_knowledge(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<SearchQuery>,
) -> ApiResult<Json<SearchResponse>> {
    let course = get_course_by_uuid(&state.db, params.course_uuid.trim()).await?;
    ensure_course_visible(&state.db, &user, &course).await?;
    let q = params.q.trim().to_string();
    if q.is_empty() {
        return Err(ApiError::unprocessable("检索问题不能为空"));
    }
    if q.chars().count() > 500 {
        return Err(ApiError::unprocessable("检索问题最多 500 字"));
    }
    let search_scope = if let Some(kp_id) = params.kp_id {
        let row: Option<(i64, i64)> =
            sqlx::query_as("SELECT id, course_id FROM knowledge_points WHERE id = ?")
                .bind(kp_id)
                .fetch_optional(&state.db)
                .await?;
        let Some((_, course_id)) = row else {
            return Err(ApiError::unprocessable("知识点不存在或不属于该课程"));
        };
        if course_id != course.id {
            return Err(ApiError::unprocessable("知识点不存在或不属于该课程"));
        }
        if user.role == "student" {
            let point_status: Option<String> =
                sqlx::query_scalar("SELECT status FROM knowledge_points WHERE id = ?")
                    .bind(kp_id)
                    .fetch_optional(&state.db)
                    .await?;
            if point_status.as_deref() != Some("published") {
                return Err(ApiError::unprocessable("知识点不存在或不属于该课程"));
            }
        }
        RetrievalScope::for_points(course.course_uuid.clone(), vec![kp_id])
    } else {
        RetrievalScope::for_course(course.course_uuid.clone())
    };
    let top_k = params.top_k.unwrap_or(5).clamp(1, 20) as usize;
    let use_llm = state.config.evidence_llm_enabled;
    match state
        .knowledge
        .search(&state.db, &search_scope, &q, top_k)
        .await
    {
        Ok(result) => {
            let pkg = super::prepare_evidence(
                &state.db,
                &state.llm,
                user.id,
                &q,
                Some(&result),
                None,
                use_llm,
            )
            .await;
            let has_evidence = pkg.status == "SUFFICIENT" || pkg.status == "PARTIAL";
            let context_preview: String = pkg.context.chars().take(1200).collect();
            let response = SearchResponse {
                query: q,
                has_evidence,
                evidence_status: pkg.status.clone(),
                usable: pkg.usable,
                evidence_report: pkg.report.clone(),
                evidence_ids: pkg.evidence_ids.clone(),
                count: result.candidates.len(),
                candidates: result.candidates.clone(),
                citations: pkg.citations.clone(),
                context_preview,
                retrieval_timings_ms: result.timings_ms.clone(),
                rerank_used: result.rerank_used,
                rerank_error: result.rerank_error.clone(),
                degraded: result.degraded,
                fallback_reason: result.fallback_reason.clone(),
                search_error: None,
            };
            Ok(Json(response))
        }
        Err(err) => {
            let pkg = super::prepare_evidence(
                &state.db,
                &state.llm,
                user.id,
                &q,
                None,
                Some(&err.message),
                use_llm,
            )
            .await;
            let response = SearchResponse {
                query: q,
                has_evidence: false,
                evidence_status: pkg.status.clone(),
                usable: false,
                evidence_report: pkg.report.clone(),
                evidence_ids: pkg.evidence_ids.clone(),
                count: 0,
                candidates: Vec::new(),
                citations: pkg.citations.clone(),
                context_preview: String::new(),
                retrieval_timings_ms: json!({}),
                rerank_used: false,
                rerank_error: String::new(),
                degraded: true,
                fallback_reason: "search_unavailable".to_string(),
                search_error: Some(err.message),
            };
            Ok(Json(response))
        }
    }
}

// ---------------------------------------------------------------------------
// Index status / rebuild
// ---------------------------------------------------------------------------

#[derive(Debug, Deserialize)]
struct IndexQuery {
    course_uuid: String,
}

async fn index_brief(pool: &SqlitePool, granularity: &str) -> ApiResult<Option<IndexBrief>> {
    let row: Option<(String, String, String, String, i64, i64, String)> = sqlx::query_as(
        "SELECT granularity, index_version, content_signature, status, total_count, built_count, updated_at \
         FROM index_state WHERE granularity = ?",
    )
    .bind(granularity)
    .fetch_optional(pool)
    .await?;
    Ok(row.map(
        |(
            granularity,
            index_version,
            content_signature,
            status,
            total_count,
            built_count,
            updated_at,
        )| IndexBrief {
            granularity,
            index_version,
            content_signature,
            status,
            total_count,
            built_count,
            updated_at,
        },
    ))
}

async fn course_status_payload(
    state: &AppState,
    course: &Course,
) -> ApiResult<IndexStatusResponse> {
    let visible = scope::visible_scope(
        &state.db,
        &RetrievalScope::for_course(course.course_uuid.clone()),
    )
    .await?;
    let mut chunk_ids: Vec<i64> = visible.chunk_ids.iter().copied().collect();
    chunk_ids.sort_unstable();
    let mut token_estimate = 0i64;
    let mut by_type: BTreeMap<String, i64> = BTreeMap::new();
    for id in &chunk_ids {
        if let Some(row) = fetch_chunk(&state.db, *id).await? {
            token_estimate += row.token_count;
            *by_type.entry(row.content_type).or_insert(0) += 1;
        }
    }
    let mut per_point: HashMap<i64, i64> = HashMap::new();
    for link in &visible.links {
        *per_point.entry(link.kp_id).or_insert(0) += 1;
    }
    let points_rows: Vec<(i64, String, String, i64, i64)> = sqlx::query_as(
        "SELECT id, code, title, chapter_no, sort_order FROM knowledge_points WHERE course_id = ? ORDER BY sort_order, id",
    )
    .bind(course.id)
    .fetch_all(&state.db)
    .await?;
    let points: Vec<PointStatusPayload> = points_rows
        .into_iter()
        .map(
            |(kp_id, code, title, chapter_no, _sort)| PointStatusPayload {
                kp_id,
                code,
                title,
                chapter_no,
                chunk_count: per_point.get(&kp_id).copied().unwrap_or(0),
            },
        )
        .collect();
    let knowledge_point_index = index_brief(&state.db, GRANULARITY_KNOWLEDGE_POINT).await?;
    let knowledge_unit_index = index_brief(&state.db, GRANULARITY_KNOWLEDGE_UNIT).await?;
    let semantic_segment_index = index_brief(&state.db, GRANULARITY_SEMANTIC_SEGMENT).await?;
    let mut knowledge_engine = index::index_state_summary(&state.db).await?;
    if let Value::Object(ref mut map) = knowledge_engine {
        map.insert("matrix_cache".to_string(), state.knowledge.cache.stats());
        map.insert(
            "constants".to_string(),
            json!({
                "model_name": MODEL_NAME,
                "model_version": MODEL_VERSION,
                "encoding_config_version": ENCODING_CONFIG_VERSION,
                "index_version": DEFAULT_INDEX_VERSION,
                "dim": EMBEDDING_DIM,
            }),
        );
    }
    Ok(IndexStatusResponse {
        course_uuid: course.course_uuid.clone(),
        chunk_count: chunk_ids.len() as i64,
        token_estimate,
        by_type,
        points,
        knowledge_point_index,
        knowledge_unit_index,
        semantic_segment_index,
        knowledge_engine,
    })
}

async fn index_status(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<IndexQuery>,
) -> ApiResult<Json<IndexStatusResponse>> {
    let course = ensure_course_editor(&state.db, &user, params.course_uuid.trim()).await?;
    Ok(Json(course_status_payload(&state, &course).await?))
}

async fn rebuild_index(
    State(state): State<AppState>,
    user: AuthUser,
    Query(params): Query<IndexQuery>,
) -> ApiResult<Json<RebuildIndexResponse>> {
    let course = ensure_course_editor(&state.db, &user, params.course_uuid.trim()).await?;
    let report =
        index::build_with_encoder(&state.db, &state.config, false, &state.knowledge.encoder)
            .await?;
    state.knowledge.invalidate();
    let status = course_status_payload(&state, &course).await?;
    let state_json = serde_json::to_value(&status).unwrap_or_else(|_| json!({}));
    let note = if report.get("ok").and_then(|v| v.as_bool()).unwrap_or(false) {
        "增量索引构建完成；检索缓存已刷新".to_string()
    } else {
        "索引构建未完全成功，请检查失败列表与模型/索引状态".to_string()
    };
    Ok(Json(RebuildIndexResponse {
        course_uuid: course.course_uuid.clone(),
        state: state_json,
        report,
        note,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_split_text_fixture() {
        let samples = vec![
            r####"## 齿轮传动
齿轮传动的失效形式包括轮齿折断、齿面点蚀。## 齿轮传动
齿轮传动的失效形式包括轮齿折断、齿面点蚀。## 齿轮传动
齿轮传动的失效形式包括轮齿折断、齿面点蚀。

### 强度准则
接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。接触疲劳强度按赫兹公式计算。"####.to_string(),
            r####"机械臂由基座、连杆、关节和末端执行器组成。"####.to_string(),
            r####"## 10-2 齿轮传动的失效形式及设计准则
齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。
## 10-3 齿轮传动的精度
齿轮精度等级按国家标准选取。齿轮精度等级按国家标准选取。齿轮精度等级按国家标准选取。齿轮精度等级按国家标准选取。齿轮精度等级按国家标准选取。齿轮精度等级按国家标准选取。
## 10-4 齿轮传动的润滑
齿轮润滑方式有油池润滑和喷油润滑。齿轮润滑方式有油池润滑和喷油润滑。齿轮润滑方式有油池润滑和喷油润滑。齿轮润滑方式有油池润滑和喷油润滑。齿轮润滑方式有油池润滑和喷油润滑。齿轮润滑方式有油池润滑和喷油润滑。"####.to_string(),
            r####"短标题
## 第1章
第一节的内容较长，用于测试合并逻辑，包含多个句子。第一节的内容较长，用于测试合并逻辑，包含多个句子。第一节的内容较长，用于测试合并逻辑，包含多个句子。第一节的内容较长，用于测试合并逻辑，包含多个句子。
## 第2章
第二节的内容同样较长，用于测试合并逻辑。第二节的内容同样较长，用于测试合并逻辑。第二节的内容同样较长，用于测试合并逻辑。第二节的内容同样较长，用于测试合并逻辑。"####.to_string(),
            r####"第一段很短。

第二段也很短。"####.to_string(),
        ];
        let expected: Vec<Vec<(usize, &str)>> = vec![
            vec![
                (
                    87,
                    "5c275547fa2b9dfdb1af5f8e522ce8b3dd8a95b3982859c330383e54384e5b8e",
                ),
                (
                    387,
                    "51a5e11816ff4924dcf3768ba3e9114521f084ae239514a7b88d8c17c9f74935",
                ),
                (
                    122,
                    "a23445e968b86fe91b0ca2e6c5d09f46c0b844f52547457abf421df787b47183",
                ),
            ],
            vec![(
                21,
                "4f5b3cb745f157a16385dad4fa1f9f910877f8233f49f71a05ea396f9c0c8c03",
            )],
            vec![
                (
                    311,
                    "5a2289142d47c92d6f2381c91f9a6dadc4d4d20d3603b36817705c788ead55c3",
                ),
                (
                    100,
                    "6052c456c4e6f4e8ed551e7bc85349d7eb03f5ba6bc603eacc0d05ccb3aee32a",
                ),
                (
                    118,
                    "8fa09749f747ec08b5366f399689b656c8686dc54c391765fd9122c5ef3ab3de",
                ),
            ],
            vec![
                (
                    111,
                    "6969d0c82738318c1da246e6ef1bb8c8f9af982f183339729b50a0ef5217bf1f",
                ),
                (
                    87,
                    "c9d1d919eee7d1728b8a8ed76bba05e44979601854b91c5a184ad76d4ffd9d5d",
                ),
            ],
            vec![(
                15,
                "bb5c2b38b79881cbbdda386a8aba4d74cfac195073934bfec924ef44cf39e0b5",
            )],
        ];
        for (text, exp) in samples.iter().zip(expected.iter()) {
            let actual = split_text(text);
            let actual_sig: Vec<(usize, String)> = actual
                .iter()
                .map(|c| (c.chars().count(), content_hash(c)))
                .collect();
            let exp_sig: Vec<(usize, String)> =
                exp.iter().map(|(l, h)| (*l, h.to_string())).collect();
            assert_eq!(
                actual_sig,
                exp_sig,
                "split mismatch for text prefix {}",
                text.chars().take(20).collect::<String>()
            );
        }
    }
}
