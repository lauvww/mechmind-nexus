use std::sync::Arc;

use serde::Serialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use sqlx::SqlitePool;

use crate::config::Config;
use crate::error::ApiResult;
use crate::infra::llm::LlmClient;

pub mod content;
pub mod encoder;
pub mod evidence;
pub mod import;
pub mod index;
pub mod reranker;
pub mod scope;
pub mod search;
pub mod segment;

// ---------------------------------------------------------------------------
// Knowledge Engine 2.0 constants (must match the original local models)
// ---------------------------------------------------------------------------

pub const MODEL_NAME: &str = "ibm-granite/granite-embedding-97m-multilingual-r2";
pub const MODEL_VERSION: &str = "r2";
pub const ENCODING_CONFIG_VERSION: &str = "granite-r2-cls384-l2-v1";
pub const EMBEDDING_DIM: usize = 384;
pub const MAX_TOKENS: usize = 512;
pub const DEFAULT_INDEX_VERSION: &str = "ke2.0-v1";

pub const RERANKER_MODEL_NAME: &str = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1";
pub const RERANKER_MODEL_VERSION: &str = "mMiniLMv2-L12-H384-v1-quint8";
pub const RERANKER_MAX_LENGTH: usize = 512;

pub const GRANULARITY_KNOWLEDGE_UNIT: &str = "knowledge_unit";
pub const GRANULARITY_SEMANTIC_SEGMENT: &str = "semantic_segment";
pub const GRANULARITY_KNOWLEDGE_POINT: &str = "knowledge_point";

// ---------------------------------------------------------------------------
// Shared deterministic text helpers
// ---------------------------------------------------------------------------

pub(crate) fn sha256_hex(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    hex::encode(hasher.finalize())
}

pub(crate) fn sha256_hex_str(text: &str) -> String {
    sha256_hex(text.as_bytes())
}

/// Canonical content hash used for deduplication.
pub(crate) fn content_hash(text: &str) -> String {
    let normalized: String = text
        .replace("\r\n", "\n")
        .split('\n')
        .map(|line| line.split_whitespace().collect::<Vec<_>>().join(" "))
        .filter(|line| !line.is_empty())
        .collect::<Vec<_>>()
        .join("\n");
    sha256_hex_str(normalized.trim())
}

/// Content version stored on vectors and used for freshness checks.
/// Covers content (via canonical content_hash), title, content_type and
/// updated_at so any edit invalidates derived vectors.
pub(crate) fn chunk_content_version(
    title: &str,
    content_hash_value: &str,
    content_type: &str,
    updated_at: &str,
) -> String {
    sha256_hex_str(&format!(
        "chunk-v1\n{}\n{}\n{}\n{}",
        title, content_type, content_hash_value, updated_at
    ))
}

/// Aggregate content version of a knowledge point: code + title + all linked
/// effective chunk versions.
pub(crate) fn kp_content_version(code: &str, title: &str, sources: &[(i64, String)]) -> String {
    let mut pairs: Vec<(i64, String)> = sources.to_vec();
    pairs.sort();
    pairs.dedup();
    let mut text = format!("kp-v1\n{}\n{}\n", code, title);
    for (chunk_id, version) in pairs {
        text.push_str(&format!("{}:{}\n", chunk_id, version));
    }
    sha256_hex_str(&text)
}

/// Text shaping before Granite encoding (part of the encoding configuration).
pub(crate) fn normalize_for_embedding(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let mut parts: Vec<&str> = Vec::new();
    for line in text.lines() {
        let stripped = line.trim();
        if !stripped.is_empty() && stripped.chars().all(|c| matches!(c, '|' | '-' | ':' | ' ')) {
            continue;
        }
        if !stripped.is_empty() {
            parts.push(stripped);
        }
    }
    let joined = parts.join(" ");
    joined.chars().take(2000).collect()
}

/// Rough token estimate (CJK characters count as 1, others as 1/4).
pub(crate) fn estimate_tokens(text: &str) -> i64 {
    if text.is_empty() {
        return 0;
    }
    let mut cjk: i64 = 0;
    let mut total: i64 = 0;
    for ch in text.chars() {
        total += 1;
        let cp = ch as u32;
        if (0x3400..=0x4dbf).contains(&cp)
            || (0x4e00..=0x9fff).contains(&cp)
            || (0x3040..=0x30ff).contains(&cp)
        {
            cjk += 1;
        }
    }
    let other = (total - cjk).max(0);
    cjk + (other + 3) / 4
}

pub(crate) fn l2_normalize(vector: &mut [f32]) {
    let norm: f32 = vector.iter().map(|v| v * v).sum::<f32>().sqrt();
    if norm > 0.0 && norm.is_finite() {
        for value in vector.iter_mut() {
            *value /= norm;
        }
    }
}

pub(crate) fn vector_to_blob(vector: &[f32]) -> Vec<u8> {
    let mut blob = Vec::with_capacity(vector.len() * 4);
    for value in vector {
        blob.extend_from_slice(&value.to_le_bytes());
    }
    blob
}

pub(crate) fn blob_to_vector(blob: &[u8], dim: usize) -> Option<Vec<f32>> {
    if blob.len() != dim * 4 {
        return None;
    }
    let mut vector = Vec::with_capacity(dim);
    for chunk in blob.chunks_exact(4) {
        vector.push(f32::from_le_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]));
    }
    Some(vector)
}

// ---------------------------------------------------------------------------
// Public retrieval / evidence types
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
pub enum RetrievalScope {
    GlobalVisible,
    Course {
        course_uuid: String,
    },
    Points {
        course_uuid: String,
        kp_ids: Vec<i64>,
    },
}

impl RetrievalScope {
    pub fn global_visible() -> Self {
        Self::GlobalVisible
    }
    pub fn for_course(course_uuid: impl Into<String>) -> Self {
        Self::Course {
            course_uuid: course_uuid.into(),
        }
    }
    pub fn for_points(course_uuid: impl Into<String>, kp_ids: Vec<i64>) -> Self {
        Self::Points {
            course_uuid: course_uuid.into(),
            kp_ids,
        }
    }
    pub fn kind(&self) -> &'static str {
        match self {
            Self::GlobalVisible => "global",
            Self::Course { .. } => "course",
            Self::Points { .. } => "points",
        }
    }
    pub fn course_uuid(&self) -> Option<&str> {
        match self {
            Self::GlobalVisible => None,
            Self::Course { course_uuid } | Self::Points { course_uuid, .. } => Some(course_uuid),
        }
    }
    pub fn point_ids(&self) -> &[i64] {
        match self {
            Self::Points { kp_ids, .. } => kp_ids,
            _ => &[],
        }
    }
    pub fn scope_key(&self) -> String {
        match self {
            Self::GlobalVisible => "global".to_string(),
            Self::Course { course_uuid } => format!("course:{course_uuid}"),
            Self::Points {
                course_uuid,
                kp_ids,
            } => {
                let mut ids = kp_ids.clone();
                ids.sort_unstable();
                ids.dedup();
                let joined = ids
                    .iter()
                    .map(|id| id.to_string())
                    .collect::<Vec<_>>()
                    .join(",");
                format!("points:{course_uuid}:{joined}")
            }
        }
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct Citation {
    pub index: usize,
    pub evidence_id: String,
    pub chunk_id: i64,
    pub segment_id: Option<i64>,
    pub segment_index: Option<i64>,
    pub kp_id: Option<i64>,
    pub kp_ids: Vec<i64>,
    pub title: String,
    pub excerpt: String,
    pub content_type: String,
    pub course_uuid: String,
    pub course_title: String,
    pub score: f64,
    pub fused_score: f64,
    pub rerank_score: Option<f64>,
    pub kp_title: String,
    pub sources: Vec<String>,
    pub heading_paths: Vec<String>,
    pub parent_recovered: bool,
}

#[derive(Clone, Debug, Serialize)]
pub struct SearchHit {
    pub chunk_id: i64,
    pub kp_id: Option<i64>,
    pub kp_ids: Vec<i64>,
    pub title: String,
    pub text: String,
    pub segment_id: Option<i64>,
    pub segment_index: Option<i64>,
    pub segment_text: String,
    pub score: f64,
    pub fused_score: f64,
    pub rerank_score: Option<f64>,
    pub content_type: String,
    pub course_uuid: String,
    pub course_title: String,
    pub kp_title: String,
    pub heading_paths: Vec<String>,
    pub sources: Vec<String>,
    pub channel_scores: Value,
    pub channel_ranks: Value,
    pub semantic_score: f64,
    pub parent_recovered: bool,
}

#[derive(Clone, Debug, Serialize)]
pub struct SearchResult {
    pub query: String,
    pub scope_kind: String,
    pub scope_key: String,
    pub scope_course_uuid: Option<String>,
    pub scope_point_ids: Vec<i64>,
    pub candidates: Vec<SearchHit>,
    pub degraded: bool,
    pub fallback_reason: String,
    pub rerank_used: bool,
    pub rerank_model: String,
    pub rerank_error: String,
    pub timings_ms: Value,
    pub channels: Value,
    pub point_hits: Vec<Value>,
    pub config: Value,
}

impl SearchResult {
    pub fn empty(query: &str, scope: &RetrievalScope) -> Self {
        Self {
            query: query.to_string(),
            scope_kind: scope.kind().to_string(),
            scope_key: scope.scope_key(),
            scope_course_uuid: scope.course_uuid().map(|s| s.to_string()),
            scope_point_ids: scope.point_ids().to_vec(),
            candidates: Vec::new(),
            degraded: false,
            fallback_reason: String::new(),
            rerank_used: false,
            rerank_model: String::new(),
            rerank_error: String::new(),
            timings_ms: json!({}),
            channels: json!({}),
            point_hits: Vec::new(),
            config: json!({}),
        }
    }

    /// Reconstruct the scope of this search result for deterministic ownership
    /// verification inside the Evidence Engine.
    pub fn scope(&self) -> Option<RetrievalScope> {
        match self.scope_kind.as_str() {
            "global" => Some(RetrievalScope::GlobalVisible),
            "course" => self
                .scope_course_uuid
                .as_ref()
                .map(|uuid| RetrievalScope::Course {
                    course_uuid: uuid.clone(),
                }),
            "points" => self
                .scope_course_uuid
                .as_ref()
                .map(|uuid| RetrievalScope::Points {
                    course_uuid: uuid.clone(),
                    kp_ids: self.scope_point_ids.clone(),
                }),
            _ => None,
        }
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct EvidencePackage {
    pub status: String,
    pub usable: bool,
    pub citations: Vec<Citation>,
    pub evidence_ids: Vec<String>,
    pub context: String,
    pub report: Value,
}

impl EvidencePackage {
    pub fn uncertain(message: &str) -> Self {
        Self {
            status: "UNCERTAIN".into(),
            usable: false,
            citations: Vec::new(),
            evidence_ids: Vec::new(),
            context: String::new(),
            report: json!({
                "status": "UNCERTAIN",
                "usable": false,
                "llm_used": false,
                "llm_degraded": true,
                "degraded_reason": "uncertain",
                "reason": message,
                "requirements": [],
                "claims": [],
                "conflicts": [],
                "unsupported_aspects": [],
                "input_missing": [],
                "evidence": [],
                "citations": [],
                "validation_errors": [],
                "timings_ms": {},
            }),
        }
    }
}

pub struct KnowledgeEngine {
    pub config: Arc<Config>,
    pub encoder: encoder::GraniteEncoder,
    pub reranker: reranker::Reranker,
    pub(crate) cache: Arc<search::MatrixCache>,
}

impl KnowledgeEngine {
    pub fn new(config: Arc<Config>) -> Self {
        let encoder = encoder::GraniteEncoder::new(config.clone());
        let reranker = reranker::Reranker::new(config.clone());
        let cache = Arc::new(search::MatrixCache::new());
        Self {
            config,
            encoder,
            reranker,
            cache,
        }
    }

    pub async fn search(
        &self,
        pool: &SqlitePool,
        scope: &RetrievalScope,
        query: &str,
        top_k: usize,
    ) -> ApiResult<SearchResult> {
        search::run_search(self, pool, scope, query, top_k).await
    }

    pub fn invalidate(&self) {
        search::invalidate_cache(self);
    }
}

pub async fn prepare_evidence(
    pool: &SqlitePool,
    llm: &LlmClient,
    user_id: i64,
    query: &str,
    search_result: Option<&SearchResult>,
    search_error: Option<&str>,
    use_llm: bool,
) -> EvidencePackage {
    evidence::prepare(
        pool,
        llm,
        user_id,
        query,
        search_result,
        search_error,
        use_llm,
    )
    .await
}

pub fn router() -> axum::Router<crate::app::AppState> {
    content::router()
}
