//! Multi-granularity semantic retrieval (three local Granite vector channels
//! fused with weighted RRF, optional local Cross-Encoder rerank).

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};
use std::time::Instant;

use serde_json::{json, Map, Value};
use sqlx::{QueryBuilder, Sqlite, SqlitePool};

use crate::error::{ApiError, ApiResult};

use super::index::{chunk_signature, current_point_versions, load_chunk_metas, point_signature};
use super::scope;
use super::{
    blob_to_vector, l2_normalize, DEFAULT_INDEX_VERSION, EMBEDDING_DIM, ENCODING_CONFIG_VERSION,
    GRANULARITY_KNOWLEDGE_POINT, GRANULARITY_KNOWLEDGE_UNIT, GRANULARITY_SEMANTIC_SEGMENT,
    MODEL_NAME, MODEL_VERSION, RERANKER_MODEL_NAME,
};
use super::{KnowledgeEngine, RetrievalScope, SearchHit, SearchResult};

const RRF_K: f64 = 60.0;
const KP_WEIGHT: f64 = 0.25;
const UNIT_WEIGHT: f64 = 0.60;
const SEGMENT_WEIGHT: f64 = 1.00;
const MULTI_SEGMENT_BONUS: f64 = 0.03;
const MULTI_SEGMENT_CAP: f64 = 0.09;
const MAX_SEGMENTS_PER_PARENT: usize = 3;
const KP_EXPAND_PER_POINT: usize = 2;

#[derive(Clone, Debug)]
pub(crate) struct MatrixStore {
    pub ids: Vec<i64>,
    pub parent_ids: Vec<i64>,
    pub vectors: Vec<f32>,
    pub dim: usize,
    pub id_to_row: HashMap<i64, usize>,
    pub signature: String,
    pub index_version: String,
}

impl MatrixStore {
    fn empty(dim: usize, signature: &str, index_version: &str) -> Self {
        Self {
            ids: Vec::new(),
            parent_ids: Vec::new(),
            vectors: Vec::new(),
            dim,
            id_to_row: HashMap::new(),
            signature: signature.to_string(),
            index_version: index_version.to_string(),
        }
    }

    pub(crate) fn size(&self) -> usize {
        self.ids.len()
    }

    fn row(&self, row: usize) -> &[f32] {
        let start = row * self.dim;
        &self.vectors[start..start + self.dim]
    }
}

pub struct MatrixCache {
    stores: Mutex<HashMap<String, Arc<MatrixStore>>>,
}

impl MatrixCache {
    pub fn new() -> Self {
        Self {
            stores: Mutex::new(HashMap::new()),
        }
    }

    fn get(
        &self,
        granularity: &str,
        signature: &str,
        index_version: &str,
    ) -> Option<Arc<MatrixStore>> {
        let guard = self.stores.lock().unwrap_or_else(|e| e.into_inner());
        guard.get(granularity).and_then(|store| {
            if store.signature == signature && store.index_version == index_version {
                Some(store.clone())
            } else {
                None
            }
        })
    }

    fn put(&self, granularity: &str, store: Arc<MatrixStore>) {
        let mut guard = self.stores.lock().unwrap_or_else(|e| e.into_inner());
        guard.insert(granularity.to_string(), store);
    }

    pub fn clear(&self) {
        let mut guard = self.stores.lock().unwrap_or_else(|e| e.into_inner());
        guard.clear();
    }

    pub fn stats(&self) -> Value {
        let guard = self.stores.lock().unwrap_or_else(|e| e.into_inner());
        let mut loaded = Map::new();
        for (key, store) in guard.iter() {
            loaded.insert(
                key.clone(),
                json!({
                    "rows": store.size(),
                    "dim": store.dim,
                    "bytes": store.vectors.len() * 4,
                    "signature": store.signature,
                }),
            );
        }
        json!({"loaded": loaded})
    }
}

pub fn invalidate_cache(engine: &KnowledgeEngine) {
    engine.cache.clear();
}

fn round6(value: f64) -> f64 {
    (value * 1_000_000.0).round() / 1_000_000.0
}

fn round3(value: f64) -> f64 {
    (value * 1_000.0).round() / 1_000.0
}

fn sigmoid(value: f64) -> f64 {
    1.0 / (1.0 + (-value).exp())
}

fn parse_vector_blob(blob: &[u8]) -> Option<Vec<f32>> {
    let mut vector = blob_to_vector(blob, EMBEDDING_DIM)?;
    l2_normalize(&mut vector);
    Some(vector)
}

async fn load_unit_store(
    pool: &SqlitePool,
    meta_versions: &HashMap<i64, String>,
    signature: &str,
) -> ApiResult<MatrixStore> {
    let rows: Vec<(i64, Vec<u8>, String)> = sqlx::query_as(
        "SELECT v.chunk_id, v.vector, v.content_version FROM chunk_vectors v \
         JOIN knowledge_chunks k ON k.id = v.chunk_id \
         WHERE k.status = 'published' AND k.quality_status = 'approved' \
           AND v.status = 'ready' AND v.model = ? AND v.model_version = ? AND v.encoding_version = ? AND v.dim = ? \
         ORDER BY v.chunk_id",
    )
    .bind(MODEL_NAME)
    .bind(MODEL_VERSION)
    .bind(ENCODING_CONFIG_VERSION)
    .bind(EMBEDDING_DIM as i64)
    .fetch_all(pool)
    .await?;
    let mut store = MatrixStore::empty(EMBEDDING_DIM, signature, DEFAULT_INDEX_VERSION);
    for (chunk_id, blob, content_version) in rows {
        let Some(expected) = meta_versions.get(&chunk_id) else {
            continue;
        };
        if &content_version != expected {
            continue;
        }
        let Some(vector) = parse_vector_blob(&blob) else {
            continue;
        };
        let row = store.ids.len();
        store.id_to_row.insert(chunk_id, row);
        store.ids.push(chunk_id);
        store.vectors.extend_from_slice(&vector);
    }
    Ok(store)
}

async fn load_segment_store(
    pool: &SqlitePool,
    meta_versions: &HashMap<i64, String>,
    signature: &str,
) -> ApiResult<MatrixStore> {
    let rows: Vec<(i64, i64, Vec<u8>, String)> = sqlx::query_as(
        "SELECT s.id, s.chunk_id, s.vector, s.content_version FROM semantic_segments s \
         JOIN knowledge_chunks k ON k.id = s.chunk_id \
         WHERE k.status = 'published' AND k.quality_status = 'approved' \
           AND s.status = 'ready' AND s.model = ? AND s.model_version = ? AND s.encoding_version = ? AND s.dim = ? \
         ORDER BY s.id",
    )
    .bind(MODEL_NAME)
    .bind(MODEL_VERSION)
    .bind(ENCODING_CONFIG_VERSION)
    .bind(EMBEDDING_DIM as i64)
    .fetch_all(pool)
    .await?;
    let mut store = MatrixStore::empty(EMBEDDING_DIM, signature, DEFAULT_INDEX_VERSION);
    for (segment_id, chunk_id, blob, content_version) in rows {
        let Some(expected) = meta_versions.get(&chunk_id) else {
            continue;
        };
        if &content_version != expected {
            continue;
        }
        let Some(vector) = parse_vector_blob(&blob) else {
            continue;
        };
        let row = store.ids.len();
        store.id_to_row.insert(segment_id, row);
        store.ids.push(segment_id);
        store.parent_ids.push(chunk_id);
        store.vectors.extend_from_slice(&vector);
    }
    Ok(store)
}

async fn load_point_store(
    pool: &SqlitePool,
    point_versions: &HashMap<i64, String>,
    signature: &str,
) -> ApiResult<MatrixStore> {
    let rows: Vec<(i64, Vec<u8>, String)> = sqlx::query_as(
        "SELECT v.kp_id, v.vector, v.content_version FROM knowledge_point_vectors v \
         JOIN knowledge_points kp ON kp.id = v.kp_id \
         WHERE kp.status = 'published' \
           AND v.status = 'ready' AND v.model = ? AND v.model_version = ? AND v.encoding_version = ? AND v.dim = ? \
         ORDER BY v.kp_id",
    )
    .bind(MODEL_NAME)
    .bind(MODEL_VERSION)
    .bind(ENCODING_CONFIG_VERSION)
    .bind(EMBEDDING_DIM as i64)
    .fetch_all(pool)
    .await?;
    let mut store = MatrixStore::empty(EMBEDDING_DIM, signature, DEFAULT_INDEX_VERSION);
    for (kp_id, blob, content_version) in rows {
        let Some(expected) = point_versions.get(&kp_id) else {
            continue;
        };
        if &content_version != expected {
            continue;
        }
        let Some(vector) = parse_vector_blob(&blob) else {
            continue;
        };
        let row = store.ids.len();
        store.id_to_row.insert(kp_id, row);
        store.ids.push(kp_id);
        store.vectors.extend_from_slice(&vector);
    }
    Ok(store)
}

fn cosine_topk(
    store: &MatrixStore,
    visible: &HashSet<i64>,
    query: &[f32],
    top_k: usize,
    use_parent: bool,
) -> Vec<(i64, f64)> {
    if store.size() == 0 || top_k == 0 || visible.is_empty() {
        return Vec::new();
    }
    let mut scored: Vec<(i64, f64)> = Vec::new();
    for row in 0..store.size() {
        let key = if use_parent {
            store.parent_ids.get(row).copied().unwrap_or(store.ids[row])
        } else {
            store.ids[row]
        };
        if !visible.contains(&key) {
            continue;
        }
        let vector = store.row(row);
        let mut dot = 0.0f32;
        for i in 0..store.dim {
            dot += vector[i] * query[i];
        }
        scored.push((store.ids[row], dot as f64));
    }
    scored.sort_by(|a, b| {
        b.1.partial_cmp(&a.1)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.0.cmp(&b.0))
    });
    scored.truncate(top_k);
    scored
}

async fn fetch_segments(
    pool: &SqlitePool,
    segment_ids: &[i64],
) -> ApiResult<HashMap<i64, SegmentRow>> {
    let mut result = HashMap::new();
    if segment_ids.is_empty() {
        return Ok(result);
    }
    let unique: HashSet<i64> = segment_ids.iter().copied().collect();
    let mut qb = QueryBuilder::<Sqlite>::new(
        "SELECT id, chunk_id, segment_index, content, context_json, heading_path, content_hash FROM semantic_segments WHERE id IN (",
    );
    {
        let mut sep = qb.separated(", ");
        for id in unique {
            sep.push_bind(id);
        }
    }
    qb.push(")");
    let rows: Vec<(i64, i64, i64, String, String, String, String)> =
        qb.build_query_as().fetch_all(pool).await?;
    for (id, chunk_id, segment_index, content, context_json, heading_path, content_hash) in rows {
        let context: Value = serde_json::from_str(&context_json).unwrap_or_else(|_| json!({}));
        result.insert(
            id,
            SegmentRow {
                id,
                chunk_id,
                segment_index,
                content,
                context,
                heading_path,
                content_hash,
            },
        );
    }
    Ok(result)
}

#[derive(Clone, Debug)]
struct SegmentRow {
    id: i64,
    chunk_id: i64,
    segment_index: i64,
    content: String,
    context: Value,
    heading_path: String,
    content_hash: String,
}

async fn fetch_chunks(pool: &SqlitePool, chunk_ids: &[i64]) -> ApiResult<HashMap<i64, ChunkRow>> {
    let mut result = HashMap::new();
    if chunk_ids.is_empty() {
        return Ok(result);
    }
    let unique: HashSet<i64> = chunk_ids.iter().copied().collect();
    let mut qb = QueryBuilder::<Sqlite>::new(
        "SELECT id, title, content, content_type FROM knowledge_chunks WHERE id IN (",
    );
    {
        let mut sep = qb.separated(", ");
        for id in unique {
            sep.push_bind(id);
        }
    }
    qb.push(")");
    let rows: Vec<(i64, String, String, String)> = qb.build_query_as().fetch_all(pool).await?;
    for (id, title, content, content_type) in rows {
        result.insert(
            id,
            ChunkRow {
                id,
                title,
                content,
                content_type,
            },
        );
    }
    Ok(result)
}

#[derive(Clone, Debug)]
struct ChunkRow {
    id: i64,
    title: String,
    content: String,
    content_type: String,
}

async fn expand_point_chunks(
    pool: &SqlitePool,
    point_hits: &[(i64, f64)],
    visible_chunks: &HashSet<i64>,
    per_point: usize,
) -> ApiResult<HashMap<i64, Vec<i64>>> {
    let mut result: HashMap<i64, Vec<i64>> = HashMap::new();
    if point_hits.is_empty() || per_point == 0 {
        return Ok(result);
    }
    let kp_ids: Vec<i64> = point_hits.iter().map(|(id, _)| *id).collect();
    for id in &kp_ids {
        result.insert(*id, Vec::new());
    }
    let mut qb = QueryBuilder::<Sqlite>::new(
        "SELECT kp_id, chunk_id, relation_type, order_index FROM chunk_knowledge_points WHERE kp_id IN (",
    );
    {
        let mut sep = qb.separated(", ");
        for id in &kp_ids {
            sep.push_bind(*id);
        }
    }
    qb.push(")");
    let rows: Vec<(i64, i64, String, i64)> = qb.build_query_as().fetch_all(pool).await?;
    let mut grouped: HashMap<i64, Vec<(i64, i64, i64)>> = HashMap::new();
    for (kp_id, chunk_id, relation, order_index) in rows {
        if !visible_chunks.contains(&chunk_id) {
            continue;
        }
        grouped.entry(kp_id).or_default().push((
            if relation == "core" { 0 } else { 1 },
            order_index,
            chunk_id,
        ));
    }
    for kp_id in kp_ids {
        let mut items = grouped.remove(&kp_id).unwrap_or_default();
        items.sort_unstable();
        items.dedup();
        let chunks: Vec<i64> = items
            .into_iter()
            .take(per_point)
            .map(|(_, _, cid)| cid)
            .collect();
        result.insert(kp_id, chunks);
    }
    Ok(result)
}

async fn fetch_point_titles(pool: &SqlitePool, kp_ids: &[i64]) -> ApiResult<HashMap<i64, String>> {
    let mut result = HashMap::new();
    if kp_ids.is_empty() {
        return Ok(result);
    }
    let unique: HashSet<i64> = kp_ids.iter().copied().collect();
    let mut qb =
        QueryBuilder::<Sqlite>::new("SELECT id, title FROM knowledge_points WHERE id IN (");
    {
        let mut sep = qb.separated(", ");
        for id in unique {
            sep.push_bind(id);
        }
    }
    qb.push(")");
    let rows: Vec<(i64, String)> = qb.build_query_as().fetch_all(pool).await?;
    for (id, title) in rows {
        result.insert(id, title);
    }
    Ok(result)
}

async fn require_ready_state(
    pool: &SqlitePool,
    granularity: &str,
    expected_signature: &str,
) -> ApiResult<String> {
    let row: Option<(String, String, String, String)> = sqlx::query_as(
        "SELECT granularity, index_version, content_signature, status FROM index_state WHERE granularity = ?",
    )
    .bind(granularity)
    .fetch_optional(pool)
    .await?;
    let Some((_granularity, index_version, content_signature, status)) = row else {
        return Err(ApiError::service_unavailable("知识向量索引尚未构建"));
    };
    if status != "ready" {
        return Err(ApiError::service_unavailable(format!(
            "知识向量索引不可用（{} 状态：{}）",
            granularity, status
        )));
    }
    if index_version != DEFAULT_INDEX_VERSION {
        return Err(ApiError::service_unavailable(format!(
            "知识向量索引版本不匹配（{}：{}）",
            granularity, index_version
        )));
    }
    if content_signature != expected_signature {
        return Err(ApiError::service_unavailable(format!(
            "知识向量索引已过期（{}），请重建索引",
            granularity
        )));
    }
    Ok(index_version)
}

pub async fn run_search(
    engine: &KnowledgeEngine,
    pool: &SqlitePool,
    scope: &RetrievalScope,
    query: &str,
    top_k: usize,
) -> ApiResult<SearchResult> {
    let started = Instant::now();
    let cleaned = query.trim().to_string();
    if cleaned.is_empty() {
        let mut result = SearchResult::empty(&cleaned, scope);
        result.fallback_reason = "empty_query".to_string();
        return Ok(result);
    }

    // 1) Validate index states and current corpus signatures.
    let metas = load_chunk_metas(pool).await?;
    let chunk_sig = chunk_signature(&metas);
    let meta_versions: HashMap<i64, String> = metas
        .iter()
        .map(|m| (m.id, m.content_version.clone()))
        .collect();
    let point_versions = current_point_versions(pool).await?;
    let point_sig = point_signature(&point_versions);
    let unit_version = require_ready_state(pool, GRANULARITY_KNOWLEDGE_UNIT, &chunk_sig).await?;
    let segment_version =
        require_ready_state(pool, GRANULARITY_SEMANTIC_SEGMENT, &chunk_sig).await?;
    let point_version = require_ready_state(pool, GRANULARITY_KNOWLEDGE_POINT, &point_sig).await?;

    // 2) Load or reuse versioned matrices from the in-memory cache.
    let unit_store = if let Some(store) =
        engine
            .cache
            .get(GRANULARITY_KNOWLEDGE_UNIT, &chunk_sig, &unit_version)
    {
        store
    } else {
        let store = Arc::new(load_unit_store(pool, &meta_versions, &chunk_sig).await?);
        engine.cache.put(GRANULARITY_KNOWLEDGE_UNIT, store.clone());
        store
    };
    let segment_store = if let Some(store) =
        engine
            .cache
            .get(GRANULARITY_SEMANTIC_SEGMENT, &chunk_sig, &segment_version)
    {
        store
    } else {
        let store = Arc::new(load_segment_store(pool, &meta_versions, &chunk_sig).await?);
        engine
            .cache
            .put(GRANULARITY_SEMANTIC_SEGMENT, store.clone());
        store
    };
    let point_store = if let Some(store) =
        engine
            .cache
            .get(GRANULARITY_KNOWLEDGE_POINT, &point_sig, &point_version)
    {
        store
    } else {
        let store = Arc::new(load_point_store(pool, &point_versions, &point_sig).await?);
        engine.cache.put(GRANULARITY_KNOWLEDGE_POINT, store.clone());
        store
    };

    // 3) Resolve scope fresh from SQLite every query.
    let t_scope = Instant::now();
    let visible = scope::visible_scope(pool, scope).await?;
    let scope_plan_ms = t_scope.elapsed().as_secs_f64() * 1000.0;

    // 4) Encode the query exactly once.
    let t_encode = Instant::now();
    let mut query_vec = engine
        .encoder
        .encode_query_async(&cleaned, engine.config.inference_timeout_ms)
        .await?;
    let query_encode_ms = t_encode.elapsed().as_secs_f64() * 1000.0;
    if query_vec.len() != EMBEDDING_DIM {
        return Err(ApiError::service_unavailable("查询向量维度异常"));
    }
    l2_normalize(&mut query_vec);
    let norm: f32 = query_vec.iter().map(|v| v * v).sum::<f32>().sqrt();
    if norm == 0.0 || !norm.is_finite() {
        let mut result = SearchResult::empty(&cleaned, scope);
        result.fallback_reason = "empty_query_vector".to_string();
        result.timings_ms = json!({
            "scope_plan_ms": round3(scope_plan_ms),
            "query_encode_ms": round3(query_encode_ms),
            "total_ms": round3(started.elapsed().as_secs_f64() * 1000.0),
        });
        return Ok(result);
    }

    if unit_store.size() == 0 && segment_store.size() == 0 && point_store.size() == 0 {
        let mut result = SearchResult::empty(&cleaned, scope);
        result.fallback_reason = "index_empty".to_string();
        result.timings_ms = json!({
            "scope_plan_ms": round3(scope_plan_ms),
            "query_encode_ms": round3(query_encode_ms),
            "total_ms": round3(started.elapsed().as_secs_f64() * 1000.0),
        });
        return Ok(result);
    }

    // 5) Three-channel cosine recall over visible rows.
    let recall_started = Instant::now();
    let t_point = Instant::now();
    let point_hits = cosine_topk(
        &point_store,
        &visible.point_ids,
        &query_vec,
        engine.config.retrieval_kp_top_k,
        false,
    );
    let point_ms = t_point.elapsed().as_secs_f64() * 1000.0;
    let t_unit = Instant::now();
    let unit_hits = cosine_topk(
        &unit_store,
        &visible.chunk_ids,
        &query_vec,
        engine.config.retrieval_unit_top_k,
        false,
    );
    let unit_ms = t_unit.elapsed().as_secs_f64() * 1000.0;
    let t_segment = Instant::now();
    let segment_hits = cosine_topk(
        &segment_store,
        &visible.chunk_ids,
        &query_vec,
        engine.config.retrieval_segment_top_k,
        true,
    );
    let segment_ms = t_segment.elapsed().as_secs_f64() * 1000.0;
    let recall_wall_ms = recall_started.elapsed().as_secs_f64() * 1000.0;

    // 6) Weighted RRF fusion.
    let t_fuse = Instant::now();
    let point_rank: HashMap<i64, usize> = point_hits
        .iter()
        .enumerate()
        .map(|(i, (id, _))| (*id, i + 1))
        .collect();
    let point_score: HashMap<i64, f64> =
        point_hits.iter().map(|(id, score)| (*id, *score)).collect();
    let unit_rank: HashMap<i64, usize> = unit_hits
        .iter()
        .enumerate()
        .map(|(i, (id, _))| (*id, i + 1))
        .collect();
    let unit_score: HashMap<i64, f64> = unit_hits.iter().map(|(id, score)| (*id, *score)).collect();

    let segment_ids: Vec<i64> = segment_hits.iter().map(|(id, _)| *id).collect();
    let segment_rows = fetch_segments(pool, &segment_ids).await?;
    let mut segment_rank: HashMap<i64, usize> = HashMap::new();
    let mut segment_score: HashMap<i64, f64> = HashMap::new();
    let mut segments_by_parent: HashMap<i64, Vec<(usize, i64, f64)>> = HashMap::new();
    for (idx, (segment_id, score)) in segment_hits.iter().enumerate() {
        let rank = idx + 1;
        let Some(row) = segment_rows.get(segment_id) else {
            continue;
        };
        if !visible.chunk_ids.contains(&row.chunk_id) {
            continue;
        }
        segment_rank.insert(*segment_id, rank);
        segment_score.insert(*segment_id, *score);
        segments_by_parent
            .entry(row.chunk_id)
            .or_default()
            .push((rank, *segment_id, *score));
    }
    let mut parent_best_segment_rank: HashMap<i64, usize> = HashMap::new();
    let mut parent_best_segment_score: HashMap<i64, f64> = HashMap::new();
    let mut parent_unique_segments: HashMap<i64, Vec<i64>> = HashMap::new();
    for (parent, mut items) in segments_by_parent {
        items.sort_by_key(|(rank, sid, _)| (*rank, *sid));
        let mut seen_hash: HashSet<String> = HashSet::new();
        let mut unique: Vec<i64> = Vec::new();
        for (_rank, sid, _score) in &items {
            let Some(row) = segment_rows.get(sid) else {
                continue;
            };
            let ch = if row.content_hash.is_empty() {
                sid.to_string()
            } else {
                row.content_hash.clone()
            };
            if !seen_hash.insert(ch) {
                continue;
            }
            unique.push(*sid);
            if unique.len() >= MAX_SEGMENTS_PER_PARENT {
                break;
            }
        }
        if let Some((best_rank, best_sid, best_score)) = items.first() {
            parent_best_segment_rank.insert(parent, *best_rank);
            parent_best_segment_score.insert(parent, *best_score);
            let _ = best_sid;
        }
        parent_unique_segments.insert(parent, unique);
    }

    let point_expansion =
        expand_point_chunks(pool, &point_hits, &visible.chunk_ids, KP_EXPAND_PER_POINT).await?;
    let mut pool_ids: HashSet<i64> = HashSet::new();
    pool_ids.extend(unit_score.keys().copied());
    pool_ids.extend(parent_best_segment_rank.keys().copied());
    for chunks in point_expansion.values() {
        pool_ids.extend(chunks.iter().copied());
    }
    pool_ids.retain(|id| visible.chunk_ids.contains(id));

    let point_summary: Vec<Value> = point_hits
        .iter()
        .enumerate()
        .map(|(idx, (kp_id, score))| {
            json!({
                "kp_id": kp_id,
                "score": round6(*score),
                "rank": idx + 1,
                "recalled_chunk_ids": point_expansion.get(kp_id).cloned().unwrap_or_default(),
            })
        })
        .collect();

    let mut candidates: Vec<SearchHit> = Vec::new();
    if !pool_ids.is_empty() {
        let pool_list: Vec<i64> = pool_ids.iter().copied().collect();
        let chunks = fetch_chunks(pool, &pool_list).await?;
        let existing_ids: HashSet<i64> = chunks.keys().copied().collect();
        pool_ids.retain(|id| existing_ids.contains(id));

        let mut links_by_chunk: HashMap<i64, Vec<&scope::ScopeLink>> = HashMap::new();
        for link in &visible.links {
            if pool_ids.contains(&link.chunk_id) {
                links_by_chunk.entry(link.chunk_id).or_default().push(link);
            }
        }
        let all_kp_ids: Vec<i64> = links_by_chunk
            .values()
            .flat_map(|links| links.iter().map(|l| l.kp_id))
            .collect();
        let point_titles = fetch_point_titles(pool, &all_kp_ids).await?;

        for chunk_id in pool_ids {
            let Some(chunk) = chunks.get(&chunk_id) else {
                continue;
            };
            let linked = links_by_chunk.get(&chunk_id).cloned().unwrap_or_default();
            let mut sorted_links = linked.clone();
            sorted_links
                .sort_by_key(|link| (if link.relation_type == "core" { 0 } else { 1 }, link.kp_id));
            let mut kp_ids_ordered: Vec<i64> = Vec::new();
            for link in &sorted_links {
                if !kp_ids_ordered.contains(&link.kp_id) {
                    kp_ids_ordered.push(link.kp_id);
                }
            }
            let kp_id = kp_ids_ordered.first().copied();
            let mut course_uuids: Vec<String> = Vec::new();
            let mut course_names: HashMap<String, String> = HashMap::new();
            for link in &linked {
                if !link.course_uuid.is_empty() {
                    if !course_uuids.contains(&link.course_uuid) {
                        course_uuids.push(link.course_uuid.clone());
                    }
                    course_names
                        .entry(link.course_uuid.clone())
                        .or_insert_with(|| link.course_name.clone());
                }
            }
            let course_uuid = course_uuids.first().cloned().unwrap_or_default();
            let course_title = course_names.get(&course_uuid).cloned().unwrap_or_default();
            let kp_title = kp_id
                .and_then(|id| point_titles.get(&id).cloned())
                .unwrap_or_default();

            let mut sources: Vec<String> = Vec::new();
            let mut channel_scores: Map<String, Value> = Map::new();
            let mut channel_ranks: Map<String, Value> = Map::new();
            let mut fused = 0.0f64;
            let mut semantic = 0.0f64;

            // Knowledge point channel: domain boost + linked expansion.
            let matched_points: Vec<(usize, i64)> = kp_ids_ordered
                .iter()
                .filter_map(|kp| point_rank.get(kp).map(|rank| (*rank, *kp)))
                .collect();
            if let Some((best_rank, best_kp)) =
                matched_points.iter().min_by_key(|(rank, kp)| (*rank, *kp))
            {
                fused += KP_WEIGHT * (1.0 / (RRF_K + *best_rank as f64));
                let score = point_score.get(best_kp).copied().unwrap_or(0.0);
                channel_scores.insert("knowledge_point".to_string(), json!(round6(score)));
                channel_ranks.insert("knowledge_point".to_string(), json!(best_rank));
                sources.push("knowledge_point".to_string());
                semantic = semantic.max(score);
            }
            let kp_expanded: Vec<i64> = point_expansion
                .iter()
                .filter(|(_, chunks)| chunks.contains(&chunk_id))
                .map(|(kp, _)| *kp)
                .collect();
            if !kp_expanded.is_empty() && !sources.iter().any(|s| s == "knowledge_point") {
                if let Some(best_kp) = kp_expanded
                    .iter()
                    .min_by_key(|kp| point_rank.get(kp).copied().unwrap_or(usize::MAX))
                {
                    if let Some(rank) = point_rank.get(best_kp).copied() {
                        fused += KP_WEIGHT * (1.0 / (RRF_K + rank as f64));
                        let score = point_score.get(best_kp).copied().unwrap_or(0.0);
                        channel_scores.insert("knowledge_point".to_string(), json!(round6(score)));
                        channel_ranks.insert("knowledge_point".to_string(), json!(rank));
                        sources.push("knowledge_point".to_string());
                        semantic = semantic.max(score);
                    }
                }
            }

            if let Some(rank) = unit_rank.get(&chunk_id).copied() {
                let score = unit_score.get(&chunk_id).copied().unwrap_or(0.0);
                fused += UNIT_WEIGHT * (1.0 / (RRF_K + rank as f64));
                channel_scores.insert("knowledge_unit".to_string(), json!(round6(score)));
                channel_ranks.insert("knowledge_unit".to_string(), json!(rank));
                sources.push("knowledge_unit".to_string());
                semantic = semantic.max(score);
            }

            let mut best_segment_id: Option<i64> = None;
            let mut best_segment_index: Option<i64> = None;
            let mut best_segment_text = chunk.content.clone();
            let mut heading_paths: Vec<String> = Vec::new();
            if let Some(best_rank) = parent_best_segment_rank.get(&chunk_id).copied() {
                let score = parent_best_segment_score
                    .get(&chunk_id)
                    .copied()
                    .unwrap_or(0.0);
                fused += SEGMENT_WEIGHT * (1.0 / (RRF_K + best_rank as f64));
                channel_scores.insert("semantic_segment".to_string(), json!(round6(score)));
                channel_ranks.insert("semantic_segment".to_string(), json!(best_rank));
                sources.push("semantic_segment".to_string());
                semantic = semantic.max(score);
                let unique_ids = parent_unique_segments
                    .get(&chunk_id)
                    .cloned()
                    .unwrap_or_default();
                for sid in &unique_ids {
                    if let Some(row) = segment_rows.get(sid) {
                        if !row.heading_path.is_empty()
                            && !heading_paths.contains(&row.heading_path)
                        {
                            heading_paths.push(row.heading_path.clone());
                        }
                    }
                }
                if let Some(first_sid) = unique_ids.first() {
                    if let Some(row) = segment_rows.get(first_sid) {
                        best_segment_id = Some(row.id);
                        best_segment_index = Some(row.segment_index);
                        best_segment_text = row.content.clone();
                    }
                }
                let extra = unique_ids.len().saturating_sub(1);
                if extra > 0 {
                    fused += (MULTI_SEGMENT_BONUS * extra as f64).min(MULTI_SEGMENT_CAP);
                }
            }

            let title = if chunk.title.trim().is_empty() {
                format!("知识内容 #{}", chunk_id)
            } else {
                chunk.title.clone()
            };
            let fused_rounded = round6(fused);
            candidates.push(SearchHit {
                chunk_id,
                kp_id,
                kp_ids: kp_ids_ordered,
                title,
                text: chunk.content.clone(),
                segment_id: best_segment_id,
                segment_index: best_segment_index,
                segment_text: best_segment_text,
                score: fused_rounded,
                fused_score: fused_rounded,
                rerank_score: None,
                content_type: chunk.content_type.clone(),
                course_uuid,
                course_title,
                kp_title,
                heading_paths,
                sources,
                channel_scores: Value::Object(channel_scores),
                channel_ranks: Value::Object(channel_ranks),
                semantic_score: round6(semantic),
                parent_recovered: best_segment_id.is_some(),
            });
        }
    }
    candidates.sort_by(|a, b| {
        b.fused_score
            .partial_cmp(&a.fused_score)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.chunk_id.cmp(&b.chunk_id))
    });
    let fused_pool_size = engine.config.retrieval_fused_pool.max(1);
    if candidates.len() > fused_pool_size {
        candidates.truncate(fused_pool_size);
    }
    let fusion_ms = t_fuse.elapsed().as_secs_f64() * 1000.0;

    // 7) Optional local Cross-Encoder rerank (failure/timeout falls back to fusion).
    let t_rerank = Instant::now();
    let mut rerank_used = false;
    let mut rerank_model = String::new();
    let mut rerank_error = String::new();
    let mut rerank_infer_ms = 0.0f64;
    let ordered: Vec<SearchHit> = if !engine.config.reranker_enabled {
        rerank_error = "disabled".to_string();
        candidates
    } else if candidates.is_empty() {
        rerank_error = "no_candidates".to_string();
        candidates
    } else {
        let top_n = engine.config.reranker_top_n.max(1).min(candidates.len());
        let mut head = candidates[..top_n].to_vec();
        let tail = candidates[top_n..].to_vec();
        let texts: Vec<String> = head
            .iter()
            .map(|row| {
                let text = if row.segment_id.is_some() && !row.segment_text.is_empty() {
                    format!("{}\n{}", row.title, row.segment_text)
                } else {
                    format!("{}\n{}", row.title, row.text)
                };
                text.chars().take(2400).collect()
            })
            .collect();
        let rerank_started = Instant::now();
        let (scores, reason) = engine
            .reranker
            .score_pairs_async(&cleaned, &texts, engine.config.reranker_timeout_ms)
            .await;
        rerank_infer_ms = rerank_started.elapsed().as_secs_f64() * 1000.0;
        match scores {
            Some(values) if values.len() == head.len() => {
                for (row, score) in head.iter_mut().zip(values.iter()) {
                    row.rerank_score = Some(*score as f64);
                }
                head.sort_by(|a, b| {
                    let ra = a.rerank_score.unwrap_or(f64::NEG_INFINITY);
                    let rb = b.rerank_score.unwrap_or(f64::NEG_INFINITY);
                    rb.partial_cmp(&ra)
                        .unwrap_or(std::cmp::Ordering::Equal)
                        .then_with(|| {
                            b.fused_score
                                .partial_cmp(&a.fused_score)
                                .unwrap_or(std::cmp::Ordering::Equal)
                        })
                        .then_with(|| a.chunk_id.cmp(&b.chunk_id))
                });
                for row in head.iter_mut() {
                    row.score = round6(sigmoid(row.rerank_score.unwrap_or(0.0)));
                }
                rerank_used = true;
                rerank_model = RERANKER_MODEL_NAME.to_string();
                rerank_error.clear();
                let mut ordered = head;
                ordered.extend(tail);
                ordered
            }
            Some(_) => {
                rerank_error = "inference_failed:length_mismatch".to_string();
                candidates
            }
            None => {
                rerank_error = if reason.is_empty() {
                    "inference_failed".to_string()
                } else {
                    reason
                };
                candidates
            }
        }
    };
    let rerank_ms = t_rerank.elapsed().as_secs_f64() * 1000.0;

    let final_limit = if top_k == 0 {
        engine.config.retrieval_final_top_k.max(1)
    } else {
        top_k.max(1)
    };
    let final_candidates: Vec<SearchHit> = ordered.into_iter().take(final_limit).collect();
    let total_ms = started.elapsed().as_secs_f64() * 1000.0;

    Ok(SearchResult {
        query: cleaned,
        scope_kind: scope.kind().to_string(),
        scope_key: scope.scope_key(),
        scope_course_uuid: scope.course_uuid().map(|s| s.to_string()),
        scope_point_ids: scope.point_ids().to_vec(),
        candidates: final_candidates,
        degraded: false,
        fallback_reason: String::new(),
        rerank_used,
        rerank_model,
        rerank_error,
        timings_ms: json!({
            "scope_plan_ms": round3(scope_plan_ms),
            "query_encode_ms": round3(query_encode_ms),
            "knowledge_point_ms": round3(point_ms),
            "knowledge_unit_ms": round3(unit_ms),
            "semantic_segment_ms": round3(segment_ms),
            "parallel_recall_wall_ms": round3(recall_wall_ms),
            "recall_total_ms": round3(recall_wall_ms),
            "fusion_ms": round3(fusion_ms),
            "rerank_ms": round3(rerank_ms),
            "rerank_infer_ms": round3(rerank_infer_ms),
            "total_ms": round3(total_ms),
        }),
        channels: json!({
            "knowledge_point": point_hits.len(),
            "knowledge_unit": unit_hits.len(),
            "semantic_segment": segment_hits.len(),
        }),
        point_hits: point_summary,
        config: json!({
            "kp_top_k": engine.config.retrieval_kp_top_k,
            "unit_top_k": engine.config.retrieval_unit_top_k,
            "segment_top_k": engine.config.retrieval_segment_top_k,
            "fused_pool": engine.config.retrieval_fused_pool,
            "final_top_k": engine.config.retrieval_final_top_k,
            "rrf_k": RRF_K,
            "kp_weight": KP_WEIGHT,
            "unit_weight": UNIT_WEIGHT,
            "segment_weight": SEGMENT_WEIGHT,
            "multi_segment_bonus": MULTI_SEGMENT_BONUS,
            "multi_segment_cap": MULTI_SEGMENT_CAP,
            "max_segments_per_parent": MAX_SEGMENTS_PER_PARENT,
            "reranker_enabled": engine.config.reranker_enabled,
            "reranker_top_n": engine.config.reranker_top_n,
        }),
    })
}
