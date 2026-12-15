//! Multi-granularity local vector index builder (knowledge unit / semantic
//! segment / knowledge point) with incremental, resumable updates.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, OnceLock};
use std::time::Instant;

use serde_json::{json, Value};
use sqlx::SqlitePool;

use crate::config::Config;
use crate::db::now_iso;
use crate::error::{ApiError, ApiResult};

use super::encoder::GraniteEncoder;
use super::segment;
use super::{
    blob_to_vector, chunk_content_version, kp_content_version, normalize_for_embedding,
    sha256_hex_str, vector_to_blob, DEFAULT_INDEX_VERSION, EMBEDDING_DIM, ENCODING_CONFIG_VERSION,
    GRANULARITY_KNOWLEDGE_POINT, GRANULARITY_KNOWLEDGE_UNIT, GRANULARITY_SEMANTIC_SEGMENT,
    MODEL_NAME, MODEL_VERSION,
};

const ENCODE_BATCH: usize = 16;
const KP_DESCRIPTION_MAX_CHARS: usize = 2400;
const KP_SOURCE_CHUNKS: usize = 14;

static BUILD_LOCK: OnceLock<tokio::sync::Mutex<()>> = OnceLock::new();

#[derive(Clone, Debug)]
pub(crate) struct ChunkMeta {
    pub id: i64,
    pub title: String,
    pub content_hash: String,
    pub content_type: String,
    pub updated_at: String,
    pub content_version: String,
}

#[derive(Clone, Debug)]
struct TargetChunk {
    meta: ChunkMeta,
    content: String,
}

pub(crate) async fn load_chunk_metas(pool: &SqlitePool) -> ApiResult<Vec<ChunkMeta>> {
    let rows: Vec<(i64, String, String, String, String)> = sqlx::query_as(
        "SELECT id, title, content_hash, content_type, updated_at FROM knowledge_chunks \
         WHERE status = 'published' AND quality_status = 'approved' ORDER BY id",
    )
    .fetch_all(pool)
    .await?;
    Ok(rows
        .into_iter()
        .map(|(id, title, content_hash, content_type, updated_at)| {
            let content_version =
                chunk_content_version(&title, &content_hash, &content_type, &updated_at);
            ChunkMeta {
                id,
                title,
                content_hash,
                content_type,
                updated_at,
                content_version,
            }
        })
        .collect())
}

async fn load_target_chunks(pool: &SqlitePool) -> ApiResult<Vec<TargetChunk>> {
    let rows: Vec<(i64, String, String, String, String, String)> = sqlx::query_as(
        "SELECT id, title, content, content_hash, content_type, updated_at FROM knowledge_chunks \
         WHERE status = 'published' AND quality_status = 'approved' ORDER BY id",
    )
    .fetch_all(pool)
    .await?;
    Ok(rows
        .into_iter()
        .map(
            |(id, title, content, content_hash, content_type, updated_at)| {
                let content_version =
                    chunk_content_version(&title, &content_hash, &content_type, &updated_at);
                TargetChunk {
                    meta: ChunkMeta {
                        id,
                        title,
                        content_hash,
                        content_type,
                        updated_at,
                        content_version,
                    },
                    content,
                }
            },
        )
        .collect())
}

pub(crate) fn chunk_signature(metas: &[ChunkMeta]) -> String {
    let mut sorted: Vec<&ChunkMeta> = metas.iter().collect();
    sorted.sort_by_key(|m| m.id);
    let mut digest_input = String::new();
    for meta in &sorted {
        digest_input.push_str(&format!("{}:{}\n", meta.id, meta.content_version));
    }
    let hex = sha256_hex_str(&digest_input);
    format!("all:{}:{}", sorted.len(), &hex[..16])
}

pub(crate) async fn current_point_versions(pool: &SqlitePool) -> ApiResult<HashMap<i64, String>> {
    let metas = load_chunk_metas(pool).await?;
    let version_map: HashMap<i64, String> = metas
        .iter()
        .map(|m| (m.id, m.content_version.clone()))
        .collect();
    let points: Vec<(i64, String, String)> = sqlx::query_as(
        "SELECT id, code, title FROM knowledge_points WHERE status = 'published' ORDER BY id",
    )
    .fetch_all(pool)
    .await?;
    let links: Vec<(i64, i64)> = sqlx::query_as(
        "SELECT ckp.kp_id, ckp.chunk_id FROM chunk_knowledge_points ckp \
         JOIN knowledge_chunks k ON k.id = ckp.chunk_id \
         WHERE k.status = 'published' AND k.quality_status = 'approved'",
    )
    .fetch_all(pool)
    .await?;
    let mut sources: HashMap<i64, Vec<(i64, String)>> = HashMap::new();
    for (kp_id, chunk_id) in links {
        if let Some(version) = version_map.get(&chunk_id) {
            sources
                .entry(kp_id)
                .or_default()
                .push((chunk_id, version.clone()));
        }
    }
    let mut result = HashMap::new();
    for (kp_id, code, title) in points {
        let src = sources.remove(&kp_id).unwrap_or_default();
        result.insert(kp_id, kp_content_version(&code, &title, &src));
    }
    Ok(result)
}

pub(crate) fn point_signature(versions: &HashMap<i64, String>) -> String {
    let mut ids: Vec<i64> = versions.keys().copied().collect();
    ids.sort_unstable();
    let mut digest_input = String::new();
    for id in &ids {
        digest_input.push_str(&format!(
            "kp:{}:{}\n",
            id,
            versions.get(id).cloned().unwrap_or_default()
        ));
    }
    let hex = sha256_hex_str(&digest_input);
    format!("all:{}:{}", ids.len(), &hex[..16])
}

async fn write_index_state(
    pool: &SqlitePool,
    granularity: &str,
    signature: &str,
    status: &str,
    total: i64,
    built: i64,
    now: &str,
) -> ApiResult<()> {
    sqlx::query(
        "INSERT INTO index_state(granularity, index_version, content_signature, status, total_count, built_count, updated_at) \
         VALUES (?, ?, ?, ?, ?, ?, ?) \
         ON CONFLICT(granularity) DO UPDATE SET index_version = excluded.index_version, content_signature = excluded.content_signature, \
         status = excluded.status, total_count = excluded.total_count, built_count = excluded.built_count, updated_at = excluded.updated_at",
    )
    .bind(granularity)
    .bind(DEFAULT_INDEX_VERSION)
    .bind(signature)
    .bind(status)
    .bind(total)
    .bind(built)
    .bind(now)
    .execute(pool)
    .await?;
    Ok(())
}

fn report_json(
    granularity: &str,
    total: i64,
    encoded: i64,
    skipped: i64,
    removed: i64,
    failed: &[i64],
    started: Instant,
    status: &str,
    built: i64,
    extra: Value,
) -> Value {
    let mut obj = json!({
        "granularity": granularity,
        "status": status,
        "total": total,
        "built": built,
        "encoded": encoded,
        "skipped": skipped,
        "removed": removed,
        "failed_count": failed.len(),
        "failed": failed.iter().take(20).collect::<Vec<_>>(),
        "seconds": (started.elapsed().as_secs_f64() * 100.0).round() / 100.0,
    });
    if let (Some(map), Some(extra_map)) = (obj.as_object_mut(), extra.as_object()) {
        for (k, v) in extra_map {
            map.insert(k.clone(), v.clone());
        }
    }
    obj
}

async fn build_unit_index(
    pool: &SqlitePool,
    config: &Config,
    encoder: &GraniteEncoder,
    rebuild: bool,
    targets: &[TargetChunk],
    metas: &[ChunkMeta],
) -> ApiResult<Value> {
    let started = Instant::now();
    let signature = chunk_signature(metas);
    write_index_state(
        pool,
        GRANULARITY_KNOWLEDGE_UNIT,
        &signature,
        "building",
        targets.len() as i64,
        0,
        &now_iso(),
    )
    .await?;

    let target_ids: HashSet<i64> = metas.iter().map(|m| m.id).collect();
    let existing_rows: Vec<(i64, String, String, String, String, i64, String)> = sqlx::query_as(
        "SELECT chunk_id, model, model_version, encoding_version, content_version, dim, status FROM chunk_vectors",
    )
    .fetch_all(pool)
    .await?;
    let mut existing: HashMap<i64, (String, String, String, String, i64, String)> = HashMap::new();
    let mut removed = 0i64;
    {
        let mut tx = pool.begin().await?;
        for (chunk_id, model, model_version, encoding_version, content_version, dim, status) in
            existing_rows
        {
            if target_ids.contains(&chunk_id) {
                existing.insert(
                    chunk_id,
                    (
                        model,
                        model_version,
                        encoding_version,
                        content_version,
                        dim,
                        status,
                    ),
                );
            } else {
                sqlx::query("DELETE FROM chunk_vectors WHERE chunk_id = ?")
                    .bind(chunk_id)
                    .execute(&mut *tx)
                    .await?;
                removed += 1;
            }
        }
        if rebuild && !target_ids.is_empty() {
            // Delete existing target rows so a failed rebuild never leaves stale ready rows.
            for meta in metas {
                let res = sqlx::query("DELETE FROM chunk_vectors WHERE chunk_id = ?")
                    .bind(meta.id)
                    .execute(&mut *tx)
                    .await?;
                if res.rows_affected() > 0 {
                    removed += res.rows_affected() as i64;
                }
            }
            existing.clear();
        }
        tx.commit().await?;
    }

    let mut todo: Vec<(i64, String, String)> = Vec::new();
    let mut skipped = 0i64;
    for target in targets {
        let meta = &target.meta;
        let up_to_date =
            if let Some((model, model_version, encoding_version, content_version, dim, status)) =
                existing.get(&meta.id)
            {
                !rebuild
                    && model == MODEL_NAME
                    && model_version == MODEL_VERSION
                    && encoding_version == ENCODING_CONFIG_VERSION
                    && dim == &(EMBEDDING_DIM as i64)
                    && status == "ready"
                    && content_version == &meta.content_version
            } else {
                false
            };
        if up_to_date {
            skipped += 1;
            continue;
        }
        todo.push((
            meta.id,
            meta.content_version.clone(),
            normalize_for_embedding(&target.content),
        ));
    }

    let mut encoded = 0i64;
    let mut failed: Vec<i64> = Vec::new();
    for batch in todo.chunks(ENCODE_BATCH) {
        let texts: Vec<String> = batch.iter().map(|(_, _, text)| text.clone()).collect();
        let result = encoder
            .encode_texts_async(texts, config.inference_timeout_ms)
            .await;
        match result {
            Ok(vectors) if vectors.len() == batch.len() => {
                let now = now_iso();
                let mut tx = pool.begin().await?;
                for ((chunk_id, version, _text), vector) in batch.iter().zip(vectors.iter()) {
                    if vector.len() != EMBEDDING_DIM {
                        failed.push(*chunk_id);
                        sqlx::query("DELETE FROM chunk_vectors WHERE chunk_id = ?")
                            .bind(*chunk_id)
                            .execute(&mut *tx)
                            .await?;
                        continue;
                    }
                    let blob = vector_to_blob(vector);
                    sqlx::query(
                        "INSERT INTO chunk_vectors(chunk_id, model, model_version, encoding_version, content_version, dim, vector, status, updated_at) \
                         VALUES (?, ?, ?, ?, ?, ?, ?, 'ready', ?) \
                         ON CONFLICT(chunk_id) DO UPDATE SET model = excluded.model, model_version = excluded.model_version, \
                         encoding_version = excluded.encoding_version, content_version = excluded.content_version, dim = excluded.dim, \
                         vector = excluded.vector, status = excluded.status, updated_at = excluded.updated_at",
                    )
                    .bind(*chunk_id)
                    .bind(MODEL_NAME)
                    .bind(MODEL_VERSION)
                    .bind(ENCODING_CONFIG_VERSION)
                    .bind(version)
                    .bind(EMBEDDING_DIM as i64)
                    .bind(blob)
                    .bind(&now)
                    .execute(&mut *tx)
                    .await?;
                    encoded += 1;
                }
                tx.commit().await?;
            }
            Ok(_) => {
                for (chunk_id, _, _) in batch {
                    failed.push(*chunk_id);
                }
                delete_chunk_vectors(
                    pool,
                    &batch.iter().map(|(id, _, _)| *id).collect::<Vec<_>>(),
                )
                .await?;
            }
            Err(err) => {
                tracing::warn!("知识单元编码失败（{} 条）：{}", batch.len(), err.message);
                for (chunk_id, _, _) in batch {
                    failed.push(*chunk_id);
                }
                delete_chunk_vectors(
                    pool,
                    &batch.iter().map(|(id, _, _)| *id).collect::<Vec<_>>(),
                )
                .await?;
            }
        }
    }

    let built = skipped + encoded;
    let status = if failed.is_empty() && built == metas.len() as i64 {
        "ready"
    } else {
        "failed"
    };
    write_index_state(
        pool,
        GRANULARITY_KNOWLEDGE_UNIT,
        &signature,
        status,
        metas.len() as i64,
        built,
        &now_iso(),
    )
    .await?;
    Ok(report_json(
        GRANULARITY_KNOWLEDGE_UNIT,
        metas.len() as i64,
        encoded,
        skipped,
        removed,
        &failed,
        started,
        status,
        built,
        json!({"signature": signature}),
    ))
}

async fn delete_chunk_vectors(pool: &SqlitePool, ids: &[i64]) -> ApiResult<()> {
    if ids.is_empty() {
        return Ok(());
    }
    let mut tx = pool.begin().await?;
    for id in ids {
        sqlx::query("DELETE FROM chunk_vectors WHERE chunk_id = ?")
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    tx.commit().await?;
    Ok(())
}

async fn build_segment_index(
    pool: &SqlitePool,
    config: &Config,
    encoder: &GraniteEncoder,
    rebuild: bool,
    targets: &[TargetChunk],
    metas: &[ChunkMeta],
) -> ApiResult<Value> {
    let started = Instant::now();
    let signature = chunk_signature(metas);
    write_index_state(
        pool,
        GRANULARITY_SEMANTIC_SEGMENT,
        &signature,
        "building",
        metas.len() as i64,
        0,
        &now_iso(),
    )
    .await?;

    let target_map: HashMap<i64, &TargetChunk> = targets.iter().map(|t| (t.meta.id, t)).collect();
    let meta_versions: HashMap<i64, String> = metas
        .iter()
        .map(|m| (m.id, m.content_version.clone()))
        .collect();

    let mut removed = 0i64;
    {
        let mut tx = pool.begin().await?;
        let res = sqlx::query(
            "DELETE FROM semantic_segments WHERE chunk_id NOT IN \
             (SELECT id FROM knowledge_chunks WHERE status = 'published' AND quality_status = 'approved')",
        )
        .execute(&mut *tx)
        .await?;
        removed += res.rows_affected() as i64;
        tx.commit().await?;
    }

    let existing_rows: Vec<(i64, String, String, String, String, i64, String)> = sqlx::query_as(
        "SELECT chunk_id, model, model_version, encoding_version, content_version, dim, status FROM semantic_segments",
    )
    .fetch_all(pool)
    .await?;
    let mut existing: HashMap<i64, Vec<(String, String, String, String, i64, String)>> =
        HashMap::new();
    for (chunk_id, model, model_version, encoding_version, content_version, dim, status) in
        existing_rows
    {
        if target_map.contains_key(&chunk_id) {
            existing.entry(chunk_id).or_default().push((
                model,
                model_version,
                encoding_version,
                content_version,
                dim,
                status,
            ));
        }
    }

    let mut skipped = 0i64;
    let mut need: Vec<i64> = Vec::new();
    for target in targets {
        let meta = &target.meta;
        let up_to_date = !rebuild
            && existing
                .get(&meta.id)
                .map(|rows| {
                    !rows.is_empty()
                        && rows.iter().all(
                            |(
                                model,
                                model_version,
                                encoding_version,
                                content_version,
                                dim,
                                status,
                            )| {
                                model == MODEL_NAME
                                    && model_version == MODEL_VERSION
                                    && encoding_version == ENCODING_CONFIG_VERSION
                                    && *dim == EMBEDDING_DIM as i64
                                    && status == "ready"
                                    && content_version == &meta.content_version
                            },
                        )
                })
                .unwrap_or(false);
        if up_to_date {
            skipped += 1;
        } else {
            need.push(meta.id);
        }
    }

    let mut encoded_segments = 0i64;
    let mut reused_vectors = 0i64;
    let mut failed: Vec<i64> = Vec::new();

    for chunk_batch in need.chunks(8) {
        // Fetch unit vectors for single-segment reuse.
        let mut unit_vectors: HashMap<i64, Vec<u8>> = HashMap::new();
        {
            let mut tx = pool.begin().await?;
            for chunk_id in chunk_batch {
                let row: Option<(String, String, String, String, i64, String, Vec<u8>)> = sqlx::query_as(
                    "SELECT model, model_version, encoding_version, content_version, dim, status, vector FROM chunk_vectors WHERE chunk_id = ?",
                )
                .bind(chunk_id)
                .fetch_optional(&mut *tx)
                .await?;
                if let Some((
                    model,
                    model_version,
                    encoding_version,
                    content_version,
                    dim,
                    status,
                    blob,
                )) = row
                {
                    let expected = meta_versions.get(chunk_id).cloned().unwrap_or_default();
                    if model == MODEL_NAME
                        && model_version == MODEL_VERSION
                        && encoding_version == ENCODING_CONFIG_VERSION
                        && dim == EMBEDDING_DIM as i64
                        && status == "ready"
                        && content_version == expected
                        && blob.len() == EMBEDDING_DIM * 4
                    {
                        unit_vectors.insert(*chunk_id, blob);
                    }
                }
            }
            tx.commit().await?;
        }

        struct ChunkPlan {
            chunk_id: i64,
            drafts: Vec<segment::SegmentDraft>,
            keys: Vec<String>,
            normalized: Vec<String>,
        }
        let mut plans: Vec<ChunkPlan> = Vec::new();
        let mut encoded_cache: HashMap<String, Vec<u8>> = HashMap::new();
        let mut to_encode: Vec<(String, String)> = Vec::new();
        let mut queued: HashSet<String> = HashSet::new();
        let mut batch_reused = 0i64;

        for chunk_id in chunk_batch {
            let Some(target) = target_map.get(chunk_id) else {
                continue;
            };
            let drafts = segment::split_semantic_segments(&target.content, &target.meta.title);
            if drafts.is_empty() {
                plans.push(ChunkPlan {
                    chunk_id: *chunk_id,
                    drafts,
                    keys: Vec::new(),
                    normalized: Vec::new(),
                });
                continue;
            }
            let unit_norm = normalize_for_embedding(&target.content);
            let unit_blob = unit_vectors.get(chunk_id);
            let mut keys = Vec::with_capacity(drafts.len());
            let mut normalized_list = Vec::with_capacity(drafts.len());
            for draft in &drafts {
                let normalized = normalize_for_embedding(&draft.content);
                let key = sha256_hex_str(&normalized);
                if drafts.len() == 1 && normalized == unit_norm && unit_blob.is_some() {
                    encoded_cache.insert(key.clone(), unit_blob.unwrap().clone());
                    batch_reused += 1;
                } else if let Some(blob) = encoded_cache.get(&key) {
                    let _ = blob;
                    batch_reused += 1;
                } else if queued.insert(key.clone()) {
                    to_encode.push((key.clone(), normalized.clone()));
                }
                keys.push(key);
                normalized_list.push(normalized);
            }
            plans.push(ChunkPlan {
                chunk_id: *chunk_id,
                drafts,
                keys,
                normalized: normalized_list,
            });
        }

        if !to_encode.is_empty() {
            let texts: Vec<String> = to_encode.iter().map(|(_, text)| text.clone()).collect();
            match encoder
                .encode_texts_async(texts, config.inference_timeout_ms)
                .await
            {
                Ok(vectors) if vectors.len() == to_encode.len() => {
                    for ((key, _), vector) in to_encode.iter().zip(vectors.iter()) {
                        if vector.len() == EMBEDDING_DIM {
                            encoded_cache.insert(key.clone(), vector_to_blob(vector));
                        }
                    }
                }
                Ok(_) => {}
                Err(err) => {
                    tracing::warn!("语义片段编码失败：{}", err.message);
                }
            }
        }

        let now = now_iso();
        let mut tx = pool.begin().await?;
        for plan in plans {
            let all_available = plan.keys.iter().all(|key| encoded_cache.contains_key(key));
            if !plan.keys.is_empty() && !all_available {
                failed.push(plan.chunk_id);
                sqlx::query("UPDATE semantic_segments SET status = 'stale', updated_at = ? WHERE chunk_id = ?")
                    .bind(&now)
                    .bind(plan.chunk_id)
                    .execute(&mut *tx)
                    .await?;
                continue;
            }
            sqlx::query("DELETE FROM semantic_segments WHERE chunk_id = ?")
                .bind(plan.chunk_id)
                .execute(&mut *tx)
                .await?;
            let target = target_map.get(&plan.chunk_id).unwrap();
            for (draft, key) in plan.drafts.iter().zip(plan.keys.iter()) {
                let Some(blob) = encoded_cache.get(key) else {
                    failed.push(plan.chunk_id);
                    continue;
                };
                sqlx::query(
                    "INSERT INTO semantic_segments(chunk_id, segment_index, content, original_content, heading_path, context_json, \
                     content_hash, char_count, token_count, model, model_version, encoding_version, content_version, dim, vector, status, updated_at) \
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?)",
                )
                .bind(plan.chunk_id)
                .bind(draft.index as i64)
                .bind(&draft.content)
                .bind(&draft.original_content)
                .bind(&draft.heading_path)
                .bind(draft.context_json())
                .bind(&draft.content_hash)
                .bind(draft.char_count as i64)
                .bind(draft.token_count)
                .bind(MODEL_NAME)
                .bind(MODEL_VERSION)
                .bind(ENCODING_CONFIG_VERSION)
                .bind(&target.meta.content_version)
                .bind(EMBEDDING_DIM as i64)
                .bind(blob)
                .bind(&now)
                .execute(&mut *tx)
                .await?;
                encoded_segments += 1;
            }
        }
        tx.commit().await?;
        reused_vectors += batch_reused;
    }

    // Compute valid ready segment count and per-chunk coverage.
    let ready_rows: Vec<(i64, String, String, String, String, i64, String)> = sqlx::query_as(
        "SELECT s.chunk_id, s.model, s.model_version, s.encoding_version, s.content_version, s.dim, s.status \
         FROM semantic_segments s JOIN knowledge_chunks k ON k.id = s.chunk_id \
         WHERE k.status = 'published' AND k.quality_status = 'approved'",
    )
    .fetch_all(pool)
    .await?;
    let mut valid_segments = 0i64;
    let mut covered_chunks: HashSet<i64> = HashSet::new();
    for (chunk_id, model, model_version, encoding_version, content_version, dim, status) in
        ready_rows
    {
        let expected = meta_versions.get(&chunk_id);
        if let Some(expected) = expected {
            if model == MODEL_NAME
                && model_version == MODEL_VERSION
                && encoding_version == ENCODING_CONFIG_VERSION
                && dim == EMBEDDING_DIM as i64
                && status == "ready"
                && &content_version == expected
            {
                valid_segments += 1;
                covered_chunks.insert(chunk_id);
            }
        }
    }
    let mut coverage_ok = true;
    for target in targets {
        if !target.content.trim().is_empty() && !covered_chunks.contains(&target.meta.id) {
            coverage_ok = false;
            break;
        }
    }
    let status = if failed.is_empty() && coverage_ok {
        "ready"
    } else {
        "failed"
    };
    write_index_state(
        pool,
        GRANULARITY_SEMANTIC_SEGMENT,
        &signature,
        status,
        valid_segments,
        valid_segments,
        &now_iso(),
    )
    .await?;
    Ok(report_json(
        GRANULARITY_SEMANTIC_SEGMENT,
        metas.len() as i64,
        encoded_segments,
        skipped,
        removed,
        &failed,
        started,
        status,
        valid_segments,
        json!({"segments": valid_segments, "reused_vectors": reused_vectors, "signature": signature}),
    ))
}

fn first_excerpt(content: &str, limit: usize) -> String {
    let text = normalize_for_embedding(content);
    text.chars()
        .take(limit)
        .collect::<String>()
        .trim()
        .to_string()
}

async fn point_description(
    pool: &SqlitePool,
    meta_map: &HashMap<i64, ChunkMeta>,
    kp_id: i64,
    code: &str,
    title: &str,
) -> ApiResult<(String, Vec<(i64, String)>)> {
    let rows: Vec<(i64, String, String, String, i64)> = sqlx::query_as(
        "SELECT k.id, k.title, k.content, ckp.relation_type, ckp.order_index \
         FROM chunk_knowledge_points ckp JOIN knowledge_chunks k ON k.id = ckp.chunk_id \
         WHERE ckp.kp_id = ? AND k.status = 'published' AND k.quality_status = 'approved'",
    )
    .bind(kp_id)
    .fetch_all(pool)
    .await?;
    let mut ordered: Vec<(i64, String, String, String, i64)> = rows;
    ordered.sort_by_key(|(chunk_id, _, _, relation, order_index)| {
        (
            if relation == "core" { 0 } else { 1 },
            *order_index,
            *chunk_id,
        )
    });
    let mut seen: HashSet<i64> = HashSet::new();
    let mut sources: Vec<(i64, String)> = Vec::new();
    let mut lines: Vec<String> = Vec::new();
    let head = format!("知识点：{} {}", code, title);
    let head = head.trim().to_string();
    if !head.is_empty() {
        lines.push(head);
    }
    let mut used_chunks = 0usize;
    for (chunk_id, chunk_title, content, _relation, _order_index) in ordered {
        if !seen.insert(chunk_id) {
            continue;
        }
        let Some(meta) = meta_map.get(&chunk_id) else {
            continue;
        };
        sources.push((chunk_id, meta.content_version.clone()));
        if used_chunks >= KP_SOURCE_CHUNKS {
            continue;
        }
        let excerpt = first_excerpt(&content, 180);
        if excerpt.is_empty() {
            continue;
        }
        let label: String = chunk_title.trim().chars().take(80).collect();
        if label.is_empty() {
            lines.push(excerpt);
        } else {
            lines.push(format!("{}：{}", label, excerpt));
        }
        used_chunks += 1;
    }
    let text: String = lines
        .join("\n")
        .chars()
        .take(KP_DESCRIPTION_MAX_CHARS)
        .collect();
    Ok((text, sources))
}

async fn build_point_index(
    pool: &SqlitePool,
    config: &Config,
    encoder: &GraniteEncoder,
    rebuild: bool,
    metas: &[ChunkMeta],
) -> ApiResult<Value> {
    let started = Instant::now();
    let meta_map: HashMap<i64, ChunkMeta> = metas.iter().map(|m| (m.id, m.clone())).collect();
    let points: Vec<(i64, String, String)> = sqlx::query_as(
        "SELECT id, code, title FROM knowledge_points WHERE status = 'published' ORDER BY id",
    )
    .fetch_all(pool)
    .await?;

    let mut point_infos: Vec<(i64, String, String)> = Vec::new(); // (kp_id, version, description)
    let mut versions: HashMap<i64, String> = HashMap::new();
    for (kp_id, code, title) in &points {
        let (description, sources) =
            point_description(pool, &meta_map, *kp_id, code, title).await?;
        let version = kp_content_version(code, title, &sources);
        versions.insert(*kp_id, version.clone());
        point_infos.push((*kp_id, version, description));
    }
    let signature = point_signature(&versions);
    write_index_state(
        pool,
        GRANULARITY_KNOWLEDGE_POINT,
        &signature,
        "building",
        points.len() as i64,
        0,
        &now_iso(),
    )
    .await?;

    let target_ids: HashSet<i64> = points.iter().map(|(id, _, _)| *id).collect();
    let existing_rows: Vec<(i64, String, String, String, String, i64, String)> = sqlx::query_as(
        "SELECT kp_id, model, model_version, encoding_version, content_version, dim, status FROM knowledge_point_vectors",
    )
    .fetch_all(pool)
    .await?;
    let mut existing: HashMap<i64, (String, String, String, String, i64, String)> = HashMap::new();
    let mut removed = 0i64;
    {
        let mut tx = pool.begin().await?;
        for (kp_id, model, model_version, encoding_version, content_version, dim, status) in
            existing_rows
        {
            if target_ids.contains(&kp_id) {
                existing.insert(
                    kp_id,
                    (
                        model,
                        model_version,
                        encoding_version,
                        content_version,
                        dim,
                        status,
                    ),
                );
            } else {
                sqlx::query("DELETE FROM knowledge_point_vectors WHERE kp_id = ?")
                    .bind(kp_id)
                    .execute(&mut *tx)
                    .await?;
                removed += 1;
            }
        }
        if rebuild && !target_ids.is_empty() {
            for (kp_id, _, _) in &points {
                let res = sqlx::query("DELETE FROM knowledge_point_vectors WHERE kp_id = ?")
                    .bind(kp_id)
                    .execute(&mut *tx)
                    .await?;
                if res.rows_affected() > 0 {
                    removed += res.rows_affected() as i64;
                }
            }
            existing.clear();
        }
        tx.commit().await?;
    }

    let mut todo: Vec<(i64, String, String)> = Vec::new();
    let mut skipped = 0i64;
    for (kp_id, version, description) in point_infos {
        let up_to_date =
            if let Some((model, model_version, encoding_version, content_version, dim, status)) =
                existing.get(&kp_id)
            {
                !rebuild
                    && model == MODEL_NAME
                    && model_version == MODEL_VERSION
                    && encoding_version == ENCODING_CONFIG_VERSION
                    && *dim == EMBEDDING_DIM as i64
                    && status == "ready"
                    && content_version == &version
            } else {
                false
            };
        if up_to_date {
            skipped += 1;
            continue;
        }
        todo.push((kp_id, version, normalize_for_embedding(&description)));
    }

    let mut encoded = 0i64;
    let mut failed: Vec<i64> = Vec::new();
    for batch in todo.chunks(ENCODE_BATCH) {
        let texts: Vec<String> = batch.iter().map(|(_, _, text)| text.clone()).collect();
        let result = encoder
            .encode_texts_async(texts, config.inference_timeout_ms)
            .await;
        match result {
            Ok(vectors) if vectors.len() == batch.len() => {
                let now = now_iso();
                let mut tx = pool.begin().await?;
                for ((kp_id, version, _text), vector) in batch.iter().zip(vectors.iter()) {
                    if vector.len() != EMBEDDING_DIM {
                        failed.push(*kp_id);
                        sqlx::query("DELETE FROM knowledge_point_vectors WHERE kp_id = ?")
                            .bind(*kp_id)
                            .execute(&mut *tx)
                            .await?;
                        continue;
                    }
                    let blob = vector_to_blob(vector);
                    sqlx::query(
                        "INSERT INTO knowledge_point_vectors(kp_id, model, model_version, encoding_version, content_version, dim, vector, status, updated_at) \
                         VALUES (?, ?, ?, ?, ?, ?, ?, 'ready', ?) \
                         ON CONFLICT(kp_id) DO UPDATE SET model = excluded.model, model_version = excluded.model_version, \
                         encoding_version = excluded.encoding_version, content_version = excluded.content_version, dim = excluded.dim, \
                         vector = excluded.vector, status = excluded.status, updated_at = excluded.updated_at",
                    )
                    .bind(*kp_id)
                    .bind(MODEL_NAME)
                    .bind(MODEL_VERSION)
                    .bind(ENCODING_CONFIG_VERSION)
                    .bind(version)
                    .bind(EMBEDDING_DIM as i64)
                    .bind(blob)
                    .bind(&now)
                    .execute(&mut *tx)
                    .await?;
                    encoded += 1;
                }
                tx.commit().await?;
            }
            Ok(_) => {
                for (kp_id, _, _) in batch {
                    failed.push(*kp_id);
                }
                let mut tx = pool.begin().await?;
                for (kp_id, _, _) in batch {
                    sqlx::query("DELETE FROM knowledge_point_vectors WHERE kp_id = ?")
                        .bind(kp_id)
                        .execute(&mut *tx)
                        .await?;
                }
                tx.commit().await?;
            }
            Err(err) => {
                tracing::warn!("知识点编码失败（{} 条）：{}", batch.len(), err.message);
                for (kp_id, _, _) in batch {
                    failed.push(*kp_id);
                }
                let mut tx = pool.begin().await?;
                for (kp_id, _, _) in batch {
                    sqlx::query("DELETE FROM knowledge_point_vectors WHERE kp_id = ?")
                        .bind(kp_id)
                        .execute(&mut *tx)
                        .await?;
                }
                tx.commit().await?;
            }
        }
    }

    let built = skipped + encoded;
    let status = if failed.is_empty() && built == points.len() as i64 {
        "ready"
    } else {
        "failed"
    };
    write_index_state(
        pool,
        GRANULARITY_KNOWLEDGE_POINT,
        &signature,
        status,
        points.len() as i64,
        built,
        &now_iso(),
    )
    .await?;
    Ok(report_json(
        GRANULARITY_KNOWLEDGE_POINT,
        points.len() as i64,
        encoded,
        skipped,
        removed,
        &failed,
        started,
        status,
        built,
        json!({"signature": signature}),
    ))
}

pub async fn build_all(pool: &SqlitePool, config: &Config, rebuild: bool) -> ApiResult<Value> {
    let encoder = GraniteEncoder::new(Arc::new(config.clone()));
    build_with_encoder(pool, config, rebuild, &encoder).await
}

pub async fn build_with_encoder(
    pool: &SqlitePool,
    config: &Config,
    rebuild: bool,
    encoder: &GraniteEncoder,
) -> ApiResult<Value> {
    let lock = BUILD_LOCK.get_or_init(|| tokio::sync::Mutex::new(()));
    let _guard = lock.lock().await;
    let started = Instant::now();
    if !encoder.files_present() {
        return Err(ApiError::service_unavailable(
            "本地向量模型文件不存在（model_quint8.onnx / tokenizer.json）",
        ));
    }
    let metas = load_chunk_metas(pool).await?;
    let targets = load_target_chunks(pool).await?;

    let unit = build_unit_index(pool, config, encoder, rebuild, &targets, &metas).await?;
    let segments = build_segment_index(pool, config, encoder, rebuild, &targets, &metas).await?;
    let points = build_point_index(pool, config, encoder, rebuild, &metas).await?;

    let state = index_state_summary(pool).await?;
    let failed_any = [&unit, &segments, &points].iter().any(|report| {
        report
            .get("failed_count")
            .and_then(|v| v.as_i64())
            .unwrap_or(0)
            > 0
            || report.get("status").and_then(|v| v.as_str()) != Some("ready")
    });
    Ok(json!({
        "ok": !failed_any,
        "rebuild": rebuild,
        "index_version": DEFAULT_INDEX_VERSION,
        "model": MODEL_NAME,
        "model_version": MODEL_VERSION,
        "encoding_version": ENCODING_CONFIG_VERSION,
        "dim": EMBEDDING_DIM,
        "knowledge_unit": unit,
        "semantic_segment": segments,
        "knowledge_point": points,
        "index_state": state,
        "seconds": (started.elapsed().as_secs_f64() * 100.0).round() / 100.0,
    }))
}

pub async fn index_state_summary(pool: &SqlitePool) -> ApiResult<Value> {
    let metas = load_chunk_metas(pool).await?;
    let chunk_count = metas.len() as i64;
    let chunk_sig = chunk_signature(&metas);
    let point_versions = current_point_versions(pool).await?;
    let point_sig = point_signature(&point_versions);

    let state_rows: Vec<(String, String, String, String, i64, i64, String)> = sqlx::query_as(
        "SELECT granularity, index_version, content_signature, status, total_count, built_count, updated_at FROM index_state ORDER BY granularity",
    )
    .fetch_all(pool)
    .await?;
    let mut states: HashMap<String, Value> = HashMap::new();
    let mut state_list: Vec<Value> = Vec::new();
    for (
        granularity,
        index_version,
        content_signature,
        status,
        total_count,
        built_count,
        updated_at,
    ) in state_rows
    {
        let value = json!({
            "granularity": granularity,
            "index_version": index_version,
            "content_signature": content_signature,
            "status": status,
            "total_count": total_count,
            "built_count": built_count,
            "updated_at": updated_at,
        });
        states.insert(granularity.clone(), value.clone());
        state_list.push(value);
    }

    let unit_rows: Vec<(String, i64)> =
        sqlx::query_as("SELECT status, COUNT(*) FROM chunk_vectors GROUP BY status")
            .fetch_all(pool)
            .await?;
    let seg_rows: Vec<(String, i64)> =
        sqlx::query_as("SELECT status, COUNT(*) FROM semantic_segments GROUP BY status")
            .fetch_all(pool)
            .await?;
    let kp_rows: Vec<(String, i64)> =
        sqlx::query_as("SELECT status, COUNT(*) FROM knowledge_point_vectors GROUP BY status")
            .fetch_all(pool)
            .await?;
    let sum_ready = |rows: &[(String, i64)]| -> i64 {
        rows.iter()
            .filter(|(s, _)| s == "ready")
            .map(|(_, n)| *n)
            .sum()
    };
    let sum_other = |rows: &[(String, i64)]| -> i64 {
        rows.iter()
            .filter(|(s, _)| s != "ready")
            .map(|(_, n)| *n)
            .sum()
    };
    let unit_ready = sum_ready(&unit_rows);
    let unit_stale = sum_other(&unit_rows);
    let seg_ready = sum_ready(&seg_rows);
    let seg_stale = sum_other(&seg_rows);
    let kp_ready = sum_ready(&kp_rows);
    let kp_stale = sum_other(&kp_rows);

    let is_ready = |granularity: &str, sig: &str| -> bool {
        states
            .get(granularity)
            .map(|v| {
                v.get("status").and_then(|s| s.as_str()) == Some("ready")
                    && v.get("index_version").and_then(|s| s.as_str())
                        == Some(DEFAULT_INDEX_VERSION)
                    && v.get("content_signature").and_then(|s| s.as_str()) == Some(sig)
            })
            .unwrap_or(false)
    };

    Ok(json!({
        "chunk_count": chunk_count,
        "model_name": MODEL_NAME,
        "model_version": MODEL_VERSION,
        "encoding_config_version": ENCODING_CONFIG_VERSION,
        "index_version": DEFAULT_INDEX_VERSION,
        "dimension": EMBEDDING_DIM,
        "unit": {"ready": unit_ready, "stale": unit_stale, "missing": (chunk_count - unit_ready).max(0)},
        "semantic_segment": {"ready": seg_ready, "stale": seg_stale},
        "knowledge_point": {"ready": kp_ready, "stale": kp_stale},
        "fresh": {
            "knowledge_unit": is_ready(GRANULARITY_KNOWLEDGE_UNIT, &chunk_sig),
            "semantic_segment": is_ready(GRANULARITY_SEMANTIC_SEGMENT, &chunk_sig),
            "knowledge_point": is_ready(GRANULARITY_KNOWLEDGE_POINT, &point_sig),
        },
        "content_signatures": {
            "knowledge_unit": chunk_sig,
            "semantic_segment": chunk_sig,
            "knowledge_point": point_sig,
        },
        "meta": {
            "model": MODEL_NAME,
            "model_version": MODEL_VERSION,
            "encoding_config_version": ENCODING_CONFIG_VERSION,
            "index_version": DEFAULT_INDEX_VERSION,
            "dim": EMBEDDING_DIM,
        },
        "index_state": state_list,
    }))
}

/// Mark all index states stale (used when content changes).
pub async fn mark_all_index_state_stale(pool: &SqlitePool) -> ApiResult<()> {
    sqlx::query("UPDATE index_state SET status = 'stale', updated_at = ? WHERE status <> 'stale'")
        .bind(now_iso())
        .execute(pool)
        .await?;
    Ok(())
}

pub(crate) async fn matrix_vector_valid(blob: &[u8]) -> Option<Vec<f32>> {
    let vector = blob_to_vector(blob, EMBEDDING_DIM)?;
    let norm: f32 = vector.iter().map(|v| v * v).sum::<f32>().sqrt();
    if norm > 0.0 && norm.is_finite() {
        Some(vector.iter().map(|v| v / norm).collect())
    } else {
        Some(vector)
    }
}
