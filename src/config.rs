use std::env;
use std::path::PathBuf;

#[derive(Clone, Debug)]
pub struct Config {
    pub bind_addr: String,
    pub db_path: PathBuf,
    pub upload_dir: PathBuf,
    pub models_dir: PathBuf,
    pub assets_dir: PathBuf,
    pub web_dir: PathBuf,
    pub jwt_secret: String,
    pub access_token_minutes: i64,
    pub admin_email: String,
    pub admin_username: String,
    pub admin_password: String,
    pub embedding_threads: usize,
    pub embedding_model_dir: PathBuf,
    pub reranker_enabled: bool,
    pub reranker_model_dir: PathBuf,
    pub reranker_batch_size: usize,
    pub reranker_top_n: usize,
    pub reranker_threads: usize,
    pub reranker_timeout_ms: u64,
    pub retrieval_kp_top_k: usize,
    pub retrieval_unit_top_k: usize,
    pub retrieval_segment_top_k: usize,
    pub retrieval_fused_pool: usize,
    pub retrieval_final_top_k: usize,
    pub evidence_llm_enabled: bool,
    pub llm_timeout_seconds: u64,
    pub llm_max_retries: usize,
    pub inference_queue_size: usize,
    pub inference_timeout_ms: u64,
}

fn env_or(key: &str, default: &str) -> String {
    env::var(key)
        .ok()
        .filter(|v| !v.trim().is_empty())
        .unwrap_or_else(|| default.to_string())
}

fn env_usize(key: &str, default: usize) -> usize {
    env::var(key)
        .ok()
        .and_then(|v| v.trim().parse().ok())
        .unwrap_or(default)
}

fn env_bool(key: &str, default: bool) -> bool {
    env::var(key)
        .ok()
        .map(|v| {
            matches!(
                v.trim().to_ascii_lowercase().as_str(),
                "1" | "true" | "yes" | "on"
            )
        })
        .unwrap_or(default)
}

impl Config {
    pub fn from_env() -> Result<Self, String> {
        // Values injected by the process environment (systemd EnvironmentFile) take
        // precedence; a local `.env` in the working directory fills in the rest.
        let _ = dotenvy::dotenv();
        let jwt_secret = env::var("MECHMIND_JWT_SECRET")
            .ok()
            .filter(|v| v.trim().len() >= 32)
            .ok_or_else(|| {
                "MECHMIND_JWT_SECRET must be set to at least 32 characters".to_string()
            })?;
        if is_placeholder_secret(&jwt_secret) {
            return Err(
                "MECHMIND_JWT_SECRET is still the public template placeholder; generate a unique secret (e.g. `openssl rand -hex 32`)"
                    .to_string(),
            );
        }
        let models_dir = PathBuf::from(env_or("MECHMIND_MODELS_DIR", "models"));
        let embedding_model_dir = env::var("MECHMIND_EMBEDDING_MODEL_DIR")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| models_dir.join("granite-embedding-97m-multilingual-r2"));
        let reranker_model_dir = env::var("MECHMIND_RERANKER_MODEL_DIR")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| models_dir.join("reranker-mmarco-mMiniLMv2-L12-H384"));
        Ok(Self {
            bind_addr: env_or("MECHMIND_BIND_ADDR", "127.0.0.1:8000"),
            db_path: PathBuf::from(env_or("MECHMIND_DB_PATH", "data/mechmind.db")),
            upload_dir: PathBuf::from(env_or("MECHMIND_UPLOAD_DIR", "data/uploads")),
            models_dir,
            assets_dir: PathBuf::from(env_or("MECHMIND_ASSETS_DIR", "assets3d")),
            web_dir: PathBuf::from(env_or("MECHMIND_WEB_DIR", "web/dist")),
            jwt_secret,
            access_token_minutes: env::var("MECHMIND_ACCESS_TOKEN_MINUTES")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(7 * 24 * 60),
            admin_email: env_or("MECHMIND_ADMIN_EMAIL", ""),
            admin_username: env_or("MECHMIND_ADMIN_USERNAME", "管理员"),
            admin_password: env_or("MECHMIND_ADMIN_PASSWORD", ""),
            embedding_threads: env_usize("MECHMIND_EMBEDDING_THREADS", 1),
            embedding_model_dir,
            reranker_enabled: env_bool("MECHMIND_RERANKER_ENABLED", true),
            reranker_model_dir,
            reranker_batch_size: env_usize("MECHMIND_RERANKER_BATCH_SIZE", 4),
            reranker_top_n: env_usize("MECHMIND_RERANKER_TOP_N", 20),
            reranker_threads: env_usize("MECHMIND_RERANKER_THREADS", 1),
            reranker_timeout_ms: env_usize("MECHMIND_RERANKER_TIMEOUT_MS", 30000) as u64,
            retrieval_kp_top_k: env_usize("MECHMIND_RETRIEVAL_KP_TOP_K", 5),
            retrieval_unit_top_k: env_usize("MECHMIND_RETRIEVAL_UNIT_TOP_K", 20),
            retrieval_segment_top_k: env_usize("MECHMIND_RETRIEVAL_SEGMENT_TOP_K", 30),
            retrieval_fused_pool: env_usize("MECHMIND_RETRIEVAL_FUSED_POOL", 30),
            retrieval_final_top_k: env_usize("MECHMIND_RETRIEVAL_FINAL_TOP_K", 5),
            evidence_llm_enabled: env_bool("MECHMIND_EVIDENCE_LLM_ENABLED", true),
            llm_timeout_seconds: env_usize("MECHMIND_LLM_TIMEOUT_SECONDS", 90) as u64,
            llm_max_retries: env_usize("MECHMIND_LLM_MAX_RETRIES", 2),
            inference_queue_size: env_usize("MECHMIND_INFERENCE_QUEUE_SIZE", 32),
            inference_timeout_ms: env_usize("MECHMIND_INFERENCE_TIMEOUT_MS", 60000) as u64,
        })
    }
}

pub const LLM_KEY_ENV_PREFIX: &str = "MECHMIND_LLM_KEY_";

impl Config {
    /// User-uploaded GLB models live under the writable data directory; bundled
    /// models live under `assets3d/models`. Both are addressed by the same
    /// relative `assets.glb_path`.
    pub fn uploaded_glb_dir(&self) -> PathBuf {
        self.upload_dir.join("glb")
    }

    pub fn resolve_glb_file(&self, relative: &str) -> Option<PathBuf> {
        if relative.is_empty()
            || relative.contains("..")
            || relative.contains('\\')
            || relative.starts_with('/')
        {
            return None;
        }
        let uploaded = self.uploaded_glb_dir().join(relative);
        if uploaded.is_file() {
            return Some(uploaded);
        }
        let bundled = self.assets_dir.join("models").join(relative);
        if bundled.is_file() {
            return Some(bundled);
        }
        None
    }
}

/// Public template values that must never be accepted as real secrets.
pub fn is_placeholder_secret(value: &str) -> bool {
    let lower = value.trim().to_ascii_lowercase();
    lower.is_empty()
        || lower.contains("replace-with")
        || lower.contains("change-me")
        || lower.contains("changeme")
        || lower == "replace-with-at-least-32-random-characters"
}
