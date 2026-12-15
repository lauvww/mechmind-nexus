pub mod llm;
pub mod runs;
pub mod sse;

use crate::app::AppState;

pub fn router() -> axum::Router<AppState> {
    axum::Router::new()
        .merge(llm::admin_router())
        .merge(runs::router())
}
