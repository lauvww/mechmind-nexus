use std::collections::HashMap;

use axum::extract::{Path, Query, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sqlx::{FromRow, SqliteConnection, SqlitePool};

use crate::app::AppState;
use crate::auth::tokens::AuthUser;
use crate::courses::{can_edit_course, ensure_course_visible, get_course_by_uuid, Course};
use crate::db::now_iso;
use crate::error::{ApiError, ApiResult};

pub(crate) const SECTION_ORDER: [&str; 3] = ["core", "supplementary", "reference"];
pub(crate) const SECTION_PAGE_SIZE: i64 = 20;
pub(crate) const MAX_SECTION_PAGE_SIZE: i64 = 50;
pub(crate) const WEAK_MASTERY: f64 = 0.6;
pub(crate) const STRONG_MASTERY: f64 = 0.8;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/courses/{course_uuid}/learning", get(learning_overview))
        .route(
            "/courses/{course_uuid}/chapters/{kp_id}",
            get(chapter_detail),
        )
        .route(
            "/courses/{course_uuid}/chapters/{kp_id}/sections/{section}",
            get(chapter_sections_page),
        )
        .route(
            "/courses/{course_uuid}/chapters/{kp_id}/progress",
            post(touch_chapter_progress),
        )
        .route(
            "/courses/{course_uuid}/chapters/{kp_id}/complete",
            post(complete_chapter),
        )
}

#[derive(Debug, Clone, FromRow)]
pub(crate) struct KpRow {
    pub id: i64,
    pub course_id: i64,
    pub code: String,
    pub title: String,
    pub chapter_no: i64,
    pub sort_order: i64,
    pub group_label: String,
    pub status: String,
}

#[derive(Debug, Clone, FromRow)]
pub(crate) struct ProgressRow {
    pub kp_id: i64,
    pub status: String,
    pub last_accessed_at: String,
    pub completed_at: Option<String>,
}

#[derive(Debug, Clone, FromRow, Serialize)]
pub(crate) struct ProgressPayload {
    pub status: String,
    pub last_accessed_at: String,
    pub completed_at: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub(crate) struct MasteryRow {
    pub kp_id: i64,
    pub kp_code: String,
    pub kp_title: String,
    pub mastery: f64,
    pub attempts: i64,
    pub last_score: f64,
    pub updated_at: String,
    pub weak: bool,
}

#[derive(Debug, FromRow)]
struct MasteryRaw {
    kp_id: i64,
    kp_code: String,
    kp_title: String,
    mastery: f64,
    attempts: i64,
    last_score: f64,
    updated_at: String,
}

impl MasteryRaw {
    fn into_row(self) -> MasteryRow {
        let weak = self.mastery < WEAK_MASTERY;
        MasteryRow {
            kp_id: self.kp_id,
            kp_code: self.kp_code,
            kp_title: self.kp_title,
            mastery: self.mastery,
            attempts: self.attempts,
            last_score: self.last_score,
            updated_at: self.updated_at,
            weak,
        }
    }
}

#[derive(Debug, Serialize)]
pub(crate) struct SectionItem {
    pub title: String,
    pub content: String,
}

#[derive(Debug, FromRow)]
struct SectionRaw {
    title: String,
    content: String,
}

pub(crate) async fn get_point_row(pool: &SqlitePool, point_id: i64) -> ApiResult<Option<KpRow>> {
    let row = sqlx::query_as::<_, KpRow>(
        "SELECT id, course_id, code, title, chapter_no, sort_order, group_label, status FROM knowledge_points WHERE id = ?",
    )
    .bind(point_id)
    .fetch_optional(pool)
    .await?;
    Ok(row)
}

pub(crate) async fn ordered_points(
    pool: &SqlitePool,
    user: &AuthUser,
    course: &Course,
) -> ApiResult<Vec<KpRow>> {
    let editor = can_edit_course(pool, user, course).await?;
    let rows = if editor {
        sqlx::query_as::<_, KpRow>(
            "SELECT id, course_id, code, title, chapter_no, sort_order, group_label, status FROM knowledge_points WHERE course_id = ? ORDER BY sort_order ASC, id ASC",
        )
        .bind(course.id)
        .fetch_all(pool)
        .await?
    } else {
        sqlx::query_as::<_, KpRow>(
            "SELECT id, course_id, code, title, chapter_no, sort_order, group_label, status FROM knowledge_points WHERE course_id = ? AND status = 'published' ORDER BY sort_order ASC, id ASC",
        )
        .bind(course.id)
        .fetch_all(pool)
        .await?
    };
    Ok(rows)
}

pub(crate) async fn point_and_course(
    pool: &SqlitePool,
    user: &AuthUser,
    course_uuid: &str,
    point_id: i64,
) -> ApiResult<(Course, KpRow)> {
    let course = get_course_by_uuid(pool, course_uuid).await?;
    ensure_course_visible(pool, user, &course).await?;
    let point = sqlx::query_as::<_, KpRow>(
        "SELECT id, course_id, code, title, chapter_no, sort_order, group_label, status FROM knowledge_points WHERE id = ? AND course_id = ?",
    )
    .bind(point_id)
    .bind(course.id)
    .fetch_optional(pool)
    .await?
    .ok_or_else(|| ApiError::not_found("章节不存在"))?;
    if point.status != "published" && !can_edit_course(pool, user, &course).await? {
        return Err(ApiError::not_found("章节不存在"));
    }
    Ok((course, point))
}

pub(crate) async fn load_progress_map(
    pool: &SqlitePool,
    user_id: i64,
    course_id: i64,
) -> ApiResult<HashMap<i64, ProgressRow>> {
    let rows = sqlx::query_as::<_, ProgressRow>(
        "SELECT cp.kp_id, cp.status, cp.last_accessed_at, cp.completed_at \
         FROM chapter_progress cp JOIN knowledge_points kp ON kp.id = cp.kp_id \
         WHERE cp.user_id = ? AND kp.course_id = ?",
    )
    .bind(user_id)
    .bind(course_id)
    .fetch_all(pool)
    .await?;
    Ok(rows.into_iter().map(|row| (row.kp_id, row)).collect())
}

pub(crate) async fn load_mastery_rows(
    pool: &SqlitePool,
    user_id: i64,
    course_id: i64,
) -> ApiResult<Vec<MasteryRow>> {
    let rows = sqlx::query_as::<_, MasteryRaw>(
        "SELECT m.kp_id, kp.code AS kp_code, kp.title AS kp_title, m.mastery, m.attempts, m.last_score, m.updated_at \
         FROM mastery_records m JOIN knowledge_points kp ON kp.id = m.kp_id \
         WHERE m.user_id = ? AND kp.course_id = ? ORDER BY m.kp_id ASC",
    )
    .bind(user_id)
    .bind(course_id)
    .fetch_all(pool)
    .await?;
    Ok(rows.into_iter().map(MasteryRaw::into_row).collect())
}

pub(crate) fn progress_payload(row: Option<&ProgressRow>) -> Option<Value> {
    row.map(|row| {
        json!({
            "status": row.status,
            "last_accessed_at": row.last_accessed_at,
            "completed_at": row.completed_at,
        })
    })
}

pub(crate) async fn section_count(
    pool: &SqlitePool,
    point_id: i64,
    section: &str,
) -> ApiResult<i64> {
    let (count,): (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM chunk_knowledge_points ckp \
         JOIN knowledge_chunks kc ON kc.id = ckp.chunk_id \
         WHERE ckp.kp_id = ? AND ckp.relation_type = ? \
           AND kc.status = 'published' AND kc.quality_status = 'approved'",
    )
    .bind(point_id)
    .bind(section)
    .fetch_one(pool)
    .await?;
    Ok(count)
}

pub(crate) async fn section_page(
    pool: &SqlitePool,
    point_id: i64,
    section: &str,
    offset: i64,
    limit: i64,
) -> ApiResult<Vec<SectionItem>> {
    let rows = sqlx::query_as::<_, SectionRaw>(
        "SELECT kc.title AS title, kc.content AS content \
         FROM chunk_knowledge_points ckp \
         JOIN knowledge_chunks kc ON kc.id = ckp.chunk_id \
         WHERE ckp.kp_id = ? AND ckp.relation_type = ? \
           AND kc.status = 'published' AND kc.quality_status = 'approved' \
         ORDER BY ckp.order_index ASC, ckp.chunk_id ASC LIMIT ? OFFSET ?",
    )
    .bind(point_id)
    .bind(section)
    .bind(limit)
    .bind(offset)
    .fetch_all(pool)
    .await?;
    Ok(rows
        .into_iter()
        .map(|row| SectionItem {
            title: if row.title.trim().is_empty() {
                "未命名内容".to_string()
            } else {
                row.title
            },
            content: row.content,
        })
        .collect())
}

pub(crate) async fn prerequisites_of(
    pool: &SqlitePool,
    user: &AuthUser,
    point_id: i64,
    progress_map: &HashMap<i64, ProgressRow>,
) -> ApiResult<Vec<Value>> {
    let source_ids: Vec<i64> = sqlx::query_scalar(
        "SELECT source_kp_id FROM knowledge_point_relations WHERE target_kp_id = ? AND relation_type = 'prerequisite' ORDER BY id ASC",
    )
    .bind(point_id)
    .fetch_all(pool)
    .await?;
    if source_ids.is_empty() {
        return Ok(Vec::new());
    }
    let mut result: Vec<Value> = Vec::new();
    for source_id in source_ids {
        let Some(point) = get_point_row(pool, source_id).await? else {
            continue;
        };
        if point.status != "published" {
            continue;
        }
        let Ok(course) = get_course_by_uuid_by_id(pool, point.course_id).await else {
            continue;
        };
        let Some(course) = course else { continue };
        let visible = if course.status == "published" {
            true
        } else {
            can_edit_course(pool, user, &course).await?
        };
        if !visible {
            continue;
        }
        let status = if let Some(row) = progress_map.get(&source_id) {
            row.status.clone()
        } else {
            let row: Option<(String,)> = sqlx::query_as(
                "SELECT status FROM chapter_progress WHERE user_id = ? AND kp_id = ?",
            )
            .bind(user.id)
            .bind(source_id)
            .fetch_optional(pool)
            .await?;
            row.map(|(status,)| status)
                .unwrap_or_else(|| "not_started".to_string())
        };
        result.push(json!({
            "kp_id": point.id,
            "course_uuid": course.course_uuid,
            "course_name": course.name,
            "title": point.title,
            "chapter_no": point.chapter_no,
            "status": status,
        }));
    }
    result.sort_by(|a, b| {
        let an = a["chapter_no"].as_i64().unwrap_or(0);
        let bn = b["chapter_no"].as_i64().unwrap_or(0);
        an.cmp(&bn).then_with(|| {
            let ai = a["kp_id"].as_i64().unwrap_or(0);
            let bi = b["kp_id"].as_i64().unwrap_or(0);
            ai.cmp(&bi)
        })
    });
    Ok(result)
}

async fn get_course_by_uuid_by_id(pool: &SqlitePool, course_id: i64) -> ApiResult<Option<Course>> {
    let row = sqlx::query_as::<_, Course>(
        "SELECT id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at FROM courses WHERE id = ?",
    )
    .bind(course_id)
    .fetch_optional(pool)
    .await?;
    Ok(row)
}

async fn touch_progress_on(
    conn: &mut SqliteConnection,
    user_id: i64,
    point_id: i64,
    now: &str,
) -> ApiResult<ProgressPayload> {
    let row = sqlx::query_as::<_, ProgressPayload>(
        "INSERT INTO chapter_progress(user_id, kp_id, status, last_accessed_at, completed_at) \
         VALUES (?, ?, 'in_progress', ?, NULL) \
         ON CONFLICT(user_id, kp_id) DO UPDATE SET last_accessed_at = excluded.last_accessed_at \
         RETURNING status, last_accessed_at, completed_at",
    )
    .bind(user_id)
    .bind(point_id)
    .bind(now)
    .fetch_one(&mut *conn)
    .await?;
    Ok(row)
}

pub(crate) async fn complete_progress_on(
    conn: &mut SqliteConnection,
    user_id: i64,
    point_id: i64,
    now: &str,
) -> ApiResult<ProgressPayload> {
    let row = sqlx::query_as::<_, ProgressPayload>(
        "INSERT INTO chapter_progress(user_id, kp_id, status, last_accessed_at, completed_at) \
         VALUES (?, ?, 'completed', ?, ?) \
         ON CONFLICT(user_id, kp_id) DO UPDATE SET \
           status = 'completed', \
           last_accessed_at = excluded.last_accessed_at, \
           completed_at = COALESCE(chapter_progress.completed_at, excluded.completed_at) \
         RETURNING status, last_accessed_at, completed_at",
    )
    .bind(user_id)
    .bind(point_id)
    .bind(now)
    .bind(now)
    .fetch_one(&mut *conn)
    .await?;
    Ok(row)
}

async fn learning_overview(
    State(state): State<AppState>,
    user: AuthUser,
    Path(course_uuid): Path<String>,
) -> ApiResult<Json<Value>> {
    let course = get_course_by_uuid(&state.db, &course_uuid).await?;
    ensure_course_visible(&state.db, &user, &course).await?;

    let points = ordered_points(&state.db, &user, &course).await?;
    let point_ids: Vec<i64> = points.iter().map(|p| p.id).collect();
    let progress_map = load_progress_map(&state.db, user.id, course.id).await?;
    let mastery_rows = load_mastery_rows(&state.db, user.id, course.id).await?;
    let mastery_map: HashMap<i64, MasteryRow> =
        mastery_rows.iter().cloned().map(|r| (r.kp_id, r)).collect();
    let path = crate::learning::paths::active_path_for_course(&state.db, user.id, &course).await?;

    let mut chapters: Vec<Value> = Vec::new();
    for point in &points {
        let row = progress_map.get(&point.id);
        let status = row
            .map(|r| r.status.clone())
            .unwrap_or_else(|| "not_started".to_string());
        let mastery = mastery_map.get(&point.id).map(|m| m.mastery);
        chapters.push(json!({
            "kp_id": point.id,
            "title": point.title,
            "chapter_no": point.chapter_no,
            "group_label": point.group_label,
            "status": status,
            "mastery": mastery,
        }));
    }
    let completed = chapters
        .iter()
        .filter(|c| c["status"] == "completed")
        .count() as i64;
    let in_progress = chapters
        .iter()
        .filter(|c| c["status"] == "in_progress")
        .count() as i64;
    let not_started = chapters
        .iter()
        .filter(|c| c["status"] == "not_started")
        .count() as i64;
    let total = chapters.len() as i64;
    let percent = if total > 0 {
        ((completed as f64 * 100.0 / total as f64) + 0.5).floor() as i64
    } else {
        0
    };
    let visible_point_ids: std::collections::HashSet<i64> = point_ids.iter().copied().collect();
    let visible_mastery: Vec<MasteryRow> = mastery_rows
        .iter()
        .filter(|r| visible_point_ids.contains(&r.kp_id))
        .cloned()
        .collect();
    let mastered = visible_mastery
        .iter()
        .filter(|r| r.mastery >= STRONG_MASTERY)
        .count() as i64;
    let weak = visible_mastery
        .iter()
        .filter(|r| r.mastery < WEAK_MASTERY)
        .count() as i64;
    let visible_mastery_map: HashMap<i64, MasteryRow> = visible_mastery
        .iter()
        .cloned()
        .map(|r| (r.kp_id, r))
        .collect();

    let suggestions = build_suggestions(&points, &progress_map, &visible_mastery_map, &path);
    let continue_target = suggestions
        .get("continue")
        .cloned()
        .filter(|v| !v.is_null());
    let prerequisites = if let Some(target) = &continue_target {
        if let Some(kp_id) = target["kp_id"].as_i64() {
            prerequisites_of(&state.db, &user, kp_id, &progress_map).await?
        } else {
            Vec::new()
        }
    } else {
        Vec::new()
    };

    Ok(Json(json!({
        "course": course,
        "summary": {
            "total_chapters": total,
            "completed": completed,
            "in_progress": in_progress,
            "not_started": not_started,
            "progress_percent": percent,
            "mastered": mastered,
            "weak": weak,
            "has_mastery_records": !visible_mastery.is_empty(),
        },
        "chapters": chapters,
        "mastery": visible_mastery,
        "suggestions": {
            "continue": continue_target,
            "review": review_suggestions(&points, &visible_mastery_map),
            "prerequisites": prerequisites,
        }
    })))
}

fn build_suggestions(
    points: &[KpRow],
    progress_map: &HashMap<i64, ProgressRow>,
    mastery_map: &HashMap<i64, MasteryRow>,
    path: &Option<Value>,
) -> Value {
    let titles: HashMap<i64, &KpRow> = points.iter().map(|p| (p.id, p)).collect();
    let completed_ids: std::collections::HashSet<i64> = progress_map
        .iter()
        .filter(|(_, row)| row.status == "completed")
        .map(|(kp_id, _)| *kp_id)
        .collect();

    let brief = |kp_id: i64, reason: String, kind: &str| -> Value {
        let point = titles.get(&kp_id);
        json!({
            "kind": kind,
            "kp_id": kp_id,
            "title": point.map(|p| p.title.clone()).unwrap_or_default(),
            "chapter_no": point.map(|p| p.chapter_no).unwrap_or(0),
            "reason": reason,
        })
    };

    // 1. 最近未完成章节
    let mut resume: Option<(i64, &ProgressRow)> = None;
    for (kp_id, row) in progress_map {
        if row.status == "in_progress" && titles.contains_key(kp_id) {
            match resume {
                None => resume = Some((*kp_id, row)),
                Some((_, current)) if row.last_accessed_at > current.last_accessed_at => {
                    resume = Some((*kp_id, row));
                }
                _ => {}
            }
        }
    }
    if let Some((kp_id, _)) = resume {
        return json!({"continue": brief(kp_id, "上次学到这一章，接着往下学".to_string(), "resume")});
    }

    // 2. 学习路径下一个待学步骤
    if let Some(next_step) = path
        .as_ref()
        .and_then(|p| p.get("next_step"))
        .filter(|v| !v.is_null())
    {
        if let Some(kp_id) = next_step.get("kp_id").and_then(|v| v.as_i64()) {
            if titles.contains_key(&kp_id) {
                let action = match next_step
                    .get("action")
                    .and_then(|v| v.as_str())
                    .unwrap_or("learn")
                {
                    "practice" => "练习",
                    "review" => "复习",
                    "assess" => "测评",
                    _ => "学习",
                };
                let order = next_step
                    .get("order_index")
                    .and_then(|v| v.as_i64())
                    .unwrap_or(0);
                let reason = next_step
                    .get("reason")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim();
                let mut text = format!("学习路径第 {order} 步：{action}这一章");
                if !reason.is_empty() {
                    text.push_str(&format!("（{reason}）"));
                }
                return json!({"continue": brief(kp_id, text, "path")});
            }
        }
    }

    // 3. 薄弱章节复习
    let mut weak: Option<&MasteryRow> = None;
    for row in mastery_map.values() {
        if titles.contains_key(&row.kp_id)
            && row.mastery < WEAK_MASTERY
            && !completed_ids.contains(&row.kp_id)
            && row.attempts > 0
        {
            match weak {
                None => weak = Some(row),
                Some(current) if row.mastery < current.mastery => weak = Some(row),
                _ => {}
            }
        }
    }
    if let Some(row) = weak {
        let reason = format!(
            "掌握度 {}%，先补这一章",
            (row.mastery * 100.0).round() as i64
        );
        return json!({"continue": brief(row.kp_id, reason, "weak")});
    }

    // 4. 第一个未开始章节
    for point in points {
        if !progress_map.contains_key(&point.id) {
            return json!({"continue": brief(point.id, "从这里开始这门课".to_string(), "first")});
        }
    }

    // 5. 全部完成
    if !points.is_empty() && completed_ids.len() >= points.len() {
        let mut candidates: Vec<&MasteryRow> = mastery_map
            .values()
            .filter(|row| titles.contains_key(&row.kp_id) && completed_ids.contains(&row.kp_id))
            .collect();
        if !candidates.is_empty() {
            candidates.sort_by(|a, b| {
                a.mastery
                    .partial_cmp(&b.mastery)
                    .unwrap_or(std::cmp::Ordering::Equal)
            });
            let row = candidates[0];
            let reason = format!(
                "全部章节都学完了，复习掌握度最低的一章（{}%）",
                (row.mastery * 100.0).round() as i64
            );
            return json!({"continue": brief(row.kp_id, reason, "all_done")});
        }
        return json!({"continue": brief(points[0].id, "全部章节都学完了，回顾一下开头".to_string(), "all_done")});
    }

    json!({"continue": Value::Null})
}

fn review_suggestions(points: &[KpRow], mastery_map: &HashMap<i64, MasteryRow>) -> Vec<Value> {
    let titles: HashMap<i64, &KpRow> = points.iter().map(|p| (p.id, p)).collect();
    let mut rows: Vec<&MasteryRow> = mastery_map
        .values()
        .filter(|row| {
            titles.contains_key(&row.kp_id) && row.mastery < WEAK_MASTERY && row.attempts > 0
        })
        .collect();
    rows.sort_by(|a, b| {
        a.mastery
            .partial_cmp(&b.mastery)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| b.attempts.cmp(&a.attempts))
    });
    rows.into_iter()
        .take(5)
        .map(|row| {
            let point = titles.get(&row.kp_id);
            json!({
                "kp_id": row.kp_id,
                "title": point.map(|p| p.title.clone()).unwrap_or_default(),
                "chapter_no": point.map(|p| p.chapter_no).unwrap_or(0),
                "mastery": row.mastery,
                "attempts": row.attempts,
            })
        })
        .collect()
}

async fn chapter_detail(
    State(state): State<AppState>,
    user: AuthUser,
    Path((course_uuid, kp_id)): Path<(String, i64)>,
) -> ApiResult<Json<Value>> {
    let (course, point) = point_and_course(&state.db, &user, &course_uuid, kp_id).await?;
    let points = ordered_points(&state.db, &user, &course).await?;
    let progress_map = load_progress_map(&state.db, user.id, course.id).await?;
    let mastery_map = load_mastery_rows(&state.db, user.id, course.id).await?;
    let progress = progress_map.get(&kp_id);
    let mastery = mastery_map.into_iter().find(|m| m.kp_id == kp_id);

    #[derive(FromRow)]
    struct ChapterResourceRow {
        id: i64,
        kp_id: Option<i64>,
        resource_type: String,
        title: String,
        degraded: bool,
    }
    let resources = if user.role == "student" {
        sqlx::query_as::<_, ChapterResourceRow>(
            "SELECT id, kp_id, resource_type, title, CAST(degraded AS INTEGER) != 0 AS degraded \
             FROM resources WHERE course_id = ? AND (kp_id IS NULL OR kp_id = ?) AND status = 'approved' \
             ORDER BY id DESC",
        )
        .bind(course.id)
        .bind(kp_id)
        .fetch_all(&state.db)
        .await?
    } else {
        sqlx::query_as::<_, ChapterResourceRow>(
            "SELECT id, kp_id, resource_type, title, CAST(degraded AS INTEGER) != 0 AS degraded \
             FROM resources WHERE course_id = ? AND (kp_id IS NULL OR kp_id = ?) \
             ORDER BY id DESC",
        )
        .bind(course.id)
        .bind(kp_id)
        .fetch_all(&state.db)
        .await?
    };
    let mut chapter_resources: Vec<Value> = Vec::new();
    let mut quizzes: Vec<Value> = Vec::new();
    for row in &resources {
        chapter_resources.push(json!({
            "id": row.id,
            "title": row.title,
            "resource_type": row.resource_type,
            "degraded": row.degraded,
            "scope": if row.kp_id == Some(kp_id) { "chapter" } else { "course" },
        }));
        if row.resource_type == "quiz" && row.kp_id == Some(kp_id) {
            let (count,): (i64,) =
                sqlx::query_as("SELECT COUNT(*) FROM quiz_items WHERE resource_id = ?")
                    .bind(row.id)
                    .fetch_one(&state.db)
                    .await?;
            quizzes.push(json!({
                "id": row.id,
                "title": row.title,
                "question_count": count,
                "degraded": row.degraded,
            }));
        }
    }

    let index = points.iter().position(|p| p.id == kp_id);
    let previous_point = index.and_then(|i| if i > 0 { points.get(i - 1) } else { None });
    let next_point = index.and_then(|i| points.get(i + 1));
    let neighbor = |row: Option<&KpRow>| -> Value {
        match row {
            Some(p) => json!({"id": p.id, "title": p.title}),
            None => Value::Null,
        }
    };

    let mut sections = serde_json::Map::new();
    for section in SECTION_ORDER {
        let total = section_count(&state.db, kp_id, section).await?;
        let items = section_page(&state.db, kp_id, section, 0, SECTION_PAGE_SIZE).await?;
        sections.insert(section.to_string(), json!({"total": total, "items": items}));
    }
    let prerequisites = prerequisites_of(&state.db, &user, kp_id, &progress_map).await?;
    let status = progress
        .map(|r| r.status.clone())
        .unwrap_or_else(|| "not_started".to_string());

    Ok(Json(json!({
        "course": course,
        "chapter": {
            "id": point.id,
            "title": point.title,
            "chapter_no": point.chapter_no,
            "group_label": point.group_label,
            "status": status,
        },
        "progress": progress_payload(progress),
        "mastery": mastery,
        "sections": sections,
        "section_labels": {
            "core": "核心知识",
            "supplementary": "拓展知识",
            "reference": "参考资料",
        },
        "section_order": SECTION_ORDER,
        "resources": chapter_resources,
        "quizzes": quizzes,
        "prerequisites": prerequisites,
        "neighbors": {
            "previous": neighbor(previous_point),
            "next": neighbor(next_point),
        }
    })))
}

#[derive(Deserialize)]
struct SectionQuery {
    offset: Option<i64>,
    limit: Option<i64>,
}

async fn chapter_sections_page(
    State(state): State<AppState>,
    user: AuthUser,
    Path((course_uuid, kp_id, section)): Path<(String, i64, String)>,
    Query(params): Query<SectionQuery>,
) -> ApiResult<Json<Value>> {
    if !SECTION_ORDER.contains(&section.as_str()) {
        return Err(ApiError::not_found("未知分区"));
    }
    let offset = params.offset.unwrap_or(0);
    if offset < 0 {
        return Err(ApiError::unprocessable("offset 不能为负数"));
    }
    let limit = params.limit.unwrap_or(SECTION_PAGE_SIZE);
    if !(1..=MAX_SECTION_PAGE_SIZE).contains(&limit) {
        return Err(ApiError::unprocessable(format!(
            "limit 必须在 1~{MAX_SECTION_PAGE_SIZE} 之间"
        )));
    }
    let (_course, point) = point_and_course(&state.db, &user, &course_uuid, kp_id).await?;
    let total = section_count(&state.db, point.id, &section).await?;
    let page = section_page(&state.db, point.id, &section, offset, limit).await?;
    let items: Vec<Value> = page
        .into_iter()
        .enumerate()
        .map(|(position, item)| {
            json!({
                "index": offset + position as i64,
                "title": item.title,
                "content": item.content,
            })
        })
        .collect();
    Ok(Json(json!({
        "section": section,
        "total": total,
        "offset": offset,
        "limit": limit,
        "items": items,
    })))
}

async fn touch_chapter_progress(
    State(state): State<AppState>,
    user: AuthUser,
    Path((course_uuid, kp_id)): Path<(String, i64)>,
) -> ApiResult<Json<Value>> {
    let (_course, point) = point_and_course(&state.db, &user, &course_uuid, kp_id).await?;
    let mut conn = state.db.acquire().await?;
    let row = touch_progress_on(&mut *conn, user.id, point.id, &now_iso()).await?;
    Ok(Json(json!({"progress": row})))
}

async fn complete_chapter(
    State(state): State<AppState>,
    user: AuthUser,
    Path((course_uuid, kp_id)): Path<(String, i64)>,
) -> ApiResult<Json<Value>> {
    let (_course, point) = point_and_course(&state.db, &user, &course_uuid, kp_id).await?;
    let now = now_iso();
    let mut tx = state.db.begin().await?;
    let row = complete_progress_on(&mut *tx, user.id, point.id, &now).await?;
    // 同步当前 active 路径中对应章节的待学步骤
    let path_ids: Vec<i64> = sqlx::query_scalar(
        "SELECT DISTINCT p.id FROM learning_paths p \
         JOIN learning_path_steps s ON s.path_id = p.id \
         WHERE p.user_id = ? AND p.status = 'active' AND s.kp_id = ? AND s.status != 'completed'",
    )
    .bind(user.id)
    .bind(point.id)
    .fetch_all(&mut *tx)
    .await?;
    if !path_ids.is_empty() {
        sqlx::query(
            "UPDATE learning_path_steps SET status = 'completed', completed_at = COALESCE(completed_at, ?) \
             WHERE kp_id = ? AND status != 'completed' \
               AND path_id IN (SELECT id FROM learning_paths WHERE user_id = ? AND status = 'active')",
        )
        .bind(&now)
        .bind(point.id)
        .bind(user.id)
        .execute(&mut *tx)
        .await?;
        for path_id in path_ids {
            let (pending,): (i64,) = sqlx::query_as(
                "SELECT COUNT(*) FROM learning_path_steps WHERE path_id = ? AND status != 'completed'",
            )
            .bind(path_id)
            .fetch_one(&mut *tx)
            .await?;
            if pending == 0 {
                sqlx::query("UPDATE learning_paths SET status = 'completed', updated_at = ? WHERE id = ? AND status = 'active'")
                    .bind(&now)
                    .bind(path_id)
                    .execute(&mut *tx)
                    .await?;
            }
        }
    }
    tx.commit().await?;
    Ok(Json(json!({"progress": row})))
}
