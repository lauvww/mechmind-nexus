use std::sync::Arc;

use axum::http::StatusCode;
use axum::routing::get;
use axum::{Json, Router};
use tower_http::services::{ServeDir, ServeFile};

use crate::config::Config;
use crate::error::{ApiError, ApiResult};
use crate::infra::llm::LlmClient;
use crate::knowledge::KnowledgeEngine;

#[derive(Clone)]
pub struct AppState {
    pub db: sqlx::SqlitePool,
    pub config: Arc<Config>,
    pub knowledge: Arc<KnowledgeEngine>,
    pub llm: Arc<LlmClient>,
}

impl AppState {
    pub async fn new(db: sqlx::SqlitePool, config: Config) -> ApiResult<Self> {
        let config = Arc::new(config);
        let knowledge = Arc::new(KnowledgeEngine::new(config.clone()));
        let llm = Arc::new(LlmClient::new(config.clone()));
        Ok(Self {
            db,
            config,
            knowledge,
            llm,
        })
    }
}

async fn api_not_found() -> ApiError {
    ApiError::not_found("接口不存在")
}

pub fn build_router(state: AppState) -> Router {
    let api = Router::new()
        .merge(crate::auth::router())
        .merge(crate::courses::router())
        .merge(crate::knowledge::router())
        .merge(crate::learning::router())
        .merge(crate::resources::router())
        .merge(crate::teaching::router())
        .merge(crate::assets::router())
        .merge(crate::experiments::router())
        .merge(crate::files::router())
        .merge(crate::infra::router())
        .route("/health", get(health))
        .fallback(api_not_found);

    let web_dir = state.config.web_dir.clone();
    let index_file = web_dir.join("index.html");
    let static_service = ServeDir::new(web_dir).not_found_service(ServeFile::new(index_file));

    Router::new()
        .nest("/api", api)
        .fallback_service(static_service)
        .layer(tower_http::trace::TraceLayer::new_for_http())
        .layer(tower_http::limit::RequestBodyLimitLayer::new(
            100 * 1024 * 1024,
        ))
        .with_state(state)
}

async fn health() -> Json<serde_json::Value> {
    Json(serde_json::json!({"status": "ok", "app": "机理智枢"}))
}

pub async fn serve(state: AppState) -> ApiResult<()> {
    let addr = state.config.bind_addr.clone();
    let listener = tokio::net::TcpListener::bind(&addr)
        .await
        .map_err(|e| ApiError::internal(format!("无法监听 {addr}：{e}")))?;
    let router = build_router(state);
    axum::serve(listener, router)
        .with_graceful_shutdown(shutdown_signal())
        .await
        .map_err(|e| ApiError::internal(format!("服务运行失败：{e}")))?;
    Ok(())
}

pub fn status_code_for_error(err: &ApiError) -> StatusCode {
    err.status
}

/// Wait for SIGINT (Ctrl+C) or SIGTERM (systemd stop/restart) and shut down
/// gracefully so in-flight requests finish and SQLite flushes its WAL.
async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    #[cfg(unix)]
    let terminate = async {
        match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
            Ok(mut sig) => {
                sig.recv().await;
            }
            Err(_) => std::future::pending::<()>().await,
        }
    };
    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();
    tokio::select! {
        _ = ctrl_c => {},
        _ = terminate => {},
    }
}
