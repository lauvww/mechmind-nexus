pub mod assessment;
pub mod assistant;
pub mod paths;
pub mod profile;
pub mod progress;
pub mod wrong_questions;

use crate::app::AppState;

pub fn router() -> axum::Router<AppState> {
    axum::Router::new()
        .merge(progress::router())
        .merge(paths::router())
        .merge(assessment::router())
        .merge(wrong_questions::router())
        .merge(assistant::router())
}
