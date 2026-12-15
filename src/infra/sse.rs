use axum::response::sse::Event;
use serde::Serialize;

pub fn json_event<T: Serialize>(event: &str, data: &T) -> Event {
    let payload = serde_json::to_string(data).unwrap_or_else(|_| "{}".to_string());
    Event::default().event(event).data(payload)
}
