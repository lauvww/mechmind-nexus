use axum::extract::{Path, State};
use axum::Json;
use serde::Deserialize;
use serde_json::{json, Value};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::courses::can_edit_course;
use crate::courses::points::{get_point, KnowledgePoint};
use crate::error::{ApiError, ApiJson, ApiResult};

#[derive(Debug, sqlx::FromRow, serde::Serialize)]
pub(crate) struct RelationRow {
    id: i64,
    source_kp_id: i64,
    target_kp_id: i64,
    relation_type: String,
    weight: f64,
    created_at: String,
}

pub(crate) async fn list_relations(
    State(state): State<AppState>,
    user: AuthUser,
    Path(point_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let (kp, course) = get_point(&state.db, point_id).await?;
    crate::courses::ensure_course_visible(&state.db, &user, &course).await?;
    let outgoing: Vec<RelationRow> = sqlx::query_as(
        "SELECT id, source_kp_id, target_kp_id, relation_type, weight, created_at FROM knowledge_point_relations WHERE source_kp_id = ? ORDER BY id",
    )
    .bind(kp.id)
    .fetch_all(&state.db)
    .await?;
    let incoming: Vec<RelationRow> = sqlx::query_as(
        "SELECT id, source_kp_id, target_kp_id, relation_type, weight, created_at FROM knowledge_point_relations WHERE target_kp_id = ? ORDER BY id",
    )
    .bind(kp.id)
    .fetch_all(&state.db)
    .await?;
    let mut related_ids: Vec<i64> = outgoing
        .iter()
        .map(|r| r.target_kp_id)
        .chain(incoming.iter().map(|r| r.source_kp_id))
        .collect();
    related_ids.sort_unstable();
    related_ids.dedup();
    let mut points: Vec<KnowledgePoint> = Vec::new();
    for id in related_ids {
        if let Ok((p, _)) = get_point(&state.db, id).await {
            points.push(p);
        }
    }
    Ok(Json(json!({
        "point": kp,
        "outgoing": outgoing,
        "incoming": incoming,
        "related_points": points,
    })))
}

#[derive(Deserialize)]
pub(crate) struct RelationInput {
    target_kp_id: Option<i64>,
    relation_type: Option<String>,
    weight: Option<f64>,
}

pub(crate) async fn create_relation(
    State(state): State<AppState>,
    user: AuthUser,
    Path(point_id): Path<i64>,
    ApiJson(input): ApiJson<RelationInput>,
) -> ApiResult<Json<RelationRow>> {
    let (kp, course) = get_point(&state.db, point_id).await?;
    if !can_edit_course(&state.db, &user, &course).await? {
        return Err(ApiError::forbidden("无权维护知识点关系"));
    }
    let target_id = input
        .target_kp_id
        .ok_or_else(|| ApiError::unprocessable("target_kp_id 必填"))?;
    if target_id == kp.id {
        return Err(ApiError::unprocessable("不能关联知识点自身"));
    }
    let (target, _) = get_point(&state.db, target_id).await?;
    let relation_type = input.relation_type.unwrap_or_else(|| "related".into());
    if !matches!(
        relation_type.as_str(),
        "prerequisite" | "related" | "extension"
    ) {
        return Err(ApiError::unprocessable("关系类型无效"));
    }
    let now = crate::db::now_iso();
    let res = sqlx::query(
        "INSERT INTO knowledge_point_relations(source_kp_id, target_kp_id, relation_type, weight, created_at) VALUES (?, ?, ?, ?, ?)",
    )
    .bind(kp.id)
    .bind(target.id)
    .bind(&relation_type)
    .bind(input.weight.unwrap_or(1.0))
    .bind(&now)
    .execute(&state.db)
    .await
    .map_err(|e| if e.to_string().contains("UNIQUE") { ApiError::conflict("知识点关系已存在") } else { ApiError::from(e) })?;
    let row = sqlx::query_as::<_, RelationRow>("SELECT id, source_kp_id, target_kp_id, relation_type, weight, created_at FROM knowledge_point_relations WHERE id = ?")
        .bind(res.last_insert_rowid())
        .fetch_one(&state.db)
        .await?;
    Ok(Json(row))
}

pub(crate) async fn delete_relation(
    State(state): State<AppState>,
    user: AuthUser,
    Path(relation_id): Path<i64>,
) -> ApiResult<Json<Value>> {
    let row: Option<RelationRow> = sqlx::query_as("SELECT id, source_kp_id, target_kp_id, relation_type, weight, created_at FROM knowledge_point_relations WHERE id = ?")
        .bind(relation_id)
        .fetch_optional(&state.db)
        .await?;
    let Some(row) = row else {
        return Err(ApiError::not_found("关系不存在"));
    };
    let (_, course) = get_point(&state.db, row.source_kp_id).await?;
    if !can_edit_course(&state.db, &user, &course).await? {
        return Err(ApiError::forbidden("无权维护知识点关系"));
    }
    sqlx::query("DELETE FROM knowledge_point_relations WHERE id = ?")
        .bind(relation_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"ok": true})))
}
