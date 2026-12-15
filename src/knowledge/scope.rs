//! Retrieval scope resolution (always fresh from SQLite; no scope cache).
//!
//! Visibility rules:
//! - chunk must be `published` + `approved`, knowledge point must be `published`;
//! - GlobalVisible additionally requires the course to be `published`;
//! - Course scope restricts to points belonging to that course;
//! - Points scope expands seeds with bidirectional `related` / `extension`
//!   relations (`prerequisite` is excluded) and allows published courses plus
//!   the current course itself.

use std::collections::HashSet;

use sqlx::{QueryBuilder, Sqlite, SqlitePool};

use crate::error::{ApiError, ApiResult};

use super::RetrievalScope;

#[derive(Clone, Debug)]
pub struct ScopeLink {
    pub chunk_id: i64,
    pub kp_id: i64,
    pub relation_type: String,
    pub course_id: i64,
    pub course_uuid: String,
    pub course_name: String,
}

#[derive(Clone, Debug, Default)]
pub struct VisibleScope {
    pub links: Vec<ScopeLink>,
    pub chunk_ids: HashSet<i64>,
    pub point_ids: HashSet<i64>,
}

pub async fn related_point_ids(pool: &SqlitePool, kp_id: i64) -> ApiResult<Vec<i64>> {
    let rows: Vec<(i64, i64)> = sqlx::query_as(
        "SELECT source_kp_id, target_kp_id FROM knowledge_point_relations \
         WHERE relation_type IN ('related', 'extension') AND (source_kp_id = ? OR target_kp_id = ?)",
    )
    .bind(kp_id)
    .bind(kp_id)
    .fetch_all(pool)
    .await?;
    let mut related: Vec<i64> = Vec::new();
    for (source, target) in rows {
        if source == kp_id && target != kp_id {
            related.push(target);
        } else if target == kp_id && source != kp_id {
            related.push(source);
        }
    }
    related.sort_unstable();
    related.dedup();
    Ok(related)
}

pub async fn expand_point_ids(pool: &SqlitePool, kp_ids: &[i64]) -> ApiResult<HashSet<i64>> {
    let mut expanded: HashSet<i64> = kp_ids.iter().copied().collect();
    for kp_id in kp_ids {
        for related in related_point_ids(pool, *kp_id).await? {
            expanded.insert(related);
        }
    }
    Ok(expanded)
}

async fn course_id_for_uuid(pool: &SqlitePool, course_uuid: &str) -> ApiResult<i64> {
    let id: Option<i64> = sqlx::query_scalar("SELECT id FROM courses WHERE course_uuid = ?")
        .bind(course_uuid)
        .fetch_optional(pool)
        .await?;
    id.ok_or_else(|| ApiError::not_found("课程不存在"))
}

const LINK_BASE: &str =
    "SELECT ckp.chunk_id, ckp.kp_id, ckp.relation_type, kp.course_id, c.course_uuid, c.name \
     FROM chunk_knowledge_points ckp \
     JOIN knowledge_points kp ON kp.id = ckp.kp_id \
     JOIN courses c ON c.id = kp.course_id \
     JOIN knowledge_chunks k ON k.id = ckp.chunk_id \
     WHERE k.status = 'published' AND k.quality_status = 'approved' AND kp.status = 'published'";

async fn fetch_links(
    pool: &SqlitePool,
    scope: &RetrievalScope,
    chunk_filter: Option<&[i64]>,
) -> ApiResult<Vec<ScopeLink>> {
    let mut expanded_points: Option<HashSet<i64>> = None;
    let mut course_id: Option<i64> = None;
    match scope {
        RetrievalScope::GlobalVisible => {}
        RetrievalScope::Course { course_uuid } => {
            course_id = Some(course_id_for_uuid(pool, course_uuid).await?);
        }
        RetrievalScope::Points {
            course_uuid: _,
            kp_ids,
        } => {
            if kp_ids.is_empty() {
                return Ok(Vec::new());
            }
            let expanded = expand_point_ids(pool, kp_ids).await?;
            if expanded.is_empty() {
                return Ok(Vec::new());
            }
            expanded_points = Some(expanded);
        }
    }

    let mut qb = QueryBuilder::<Sqlite>::new(LINK_BASE);
    match scope {
        RetrievalScope::GlobalVisible => {
            qb.push(" AND c.status = 'published'");
        }
        RetrievalScope::Course { .. } => {
            qb.push(" AND kp.course_id = ")
                .push_bind(course_id.unwrap_or(0));
        }
        RetrievalScope::Points { course_uuid, .. } => {
            let expanded = expanded_points.unwrap_or_default();
            if expanded.is_empty() {
                return Ok(Vec::new());
            }
            qb.push(" AND kp.id IN (");
            {
                let mut sep = qb.separated(", ");
                for id in &expanded {
                    sep.push_bind(*id);
                }
            }
            qb.push(") AND (c.status = 'published' OR c.course_uuid = ")
                .push_bind(course_uuid.clone())
                .push(")");
        }
    }
    if let Some(ids) = chunk_filter {
        if ids.is_empty() {
            return Ok(Vec::new());
        }
        let unique: HashSet<i64> = ids.iter().copied().collect();
        qb.push(" AND ckp.chunk_id IN (");
        {
            let mut sep = qb.separated(", ");
            for id in unique {
                sep.push_bind(id);
            }
        }
        qb.push(")");
    }
    qb.push(" ORDER BY ckp.chunk_id, ckp.id");
    let rows: Vec<(i64, i64, String, i64, String, String)> =
        qb.build_query_as().fetch_all(pool).await?;
    Ok(rows
        .into_iter()
        .map(
            |(chunk_id, kp_id, relation_type, course_id, course_uuid, course_name)| ScopeLink {
                chunk_id,
                kp_id,
                relation_type,
                course_id,
                course_uuid,
                course_name,
            },
        )
        .collect())
}

pub async fn scope_links(pool: &SqlitePool, scope: &RetrievalScope) -> ApiResult<Vec<ScopeLink>> {
    fetch_links(pool, scope, None).await
}

pub async fn chunk_links(
    pool: &SqlitePool,
    scope: &RetrievalScope,
    chunk_ids: &[i64],
) -> ApiResult<Vec<ScopeLink>> {
    fetch_links(pool, scope, Some(chunk_ids)).await
}

pub async fn visible_scope(pool: &SqlitePool, scope: &RetrievalScope) -> ApiResult<VisibleScope> {
    let links = fetch_links(pool, scope, None).await?;
    let mut chunk_ids: HashSet<i64> = HashSet::new();
    let mut point_ids: HashSet<i64> = HashSet::new();
    for link in &links {
        chunk_ids.insert(link.chunk_id);
        point_ids.insert(link.kp_id);
    }
    Ok(VisibleScope {
        links,
        chunk_ids,
        point_ids,
    })
}

pub async fn visible_chunk_ids(
    pool: &SqlitePool,
    scope: &RetrievalScope,
) -> ApiResult<HashSet<i64>> {
    Ok(visible_scope(pool, scope).await?.chunk_ids)
}
