pub mod content;
pub mod generate;

use crate::app::AppState;

pub fn router() -> axum::Router<AppState> {
    axum::Router::new()
        .merge(generate::router())
        .merge(content::router())
}
