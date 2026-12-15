//! Import a versioned knowledge snapshot JSON.
//!
//! Imports are transactional and refuse to merge into a database that already
//! has courses / knowledge tables populated. All rows keep their original IDs;
//! course owners are mapped to a specified existing user (or the new admin).

use std::collections::HashSet;

use serde::Deserialize;
use serde_json::{json, Map, Value};
use sqlx::{Sqlite, SqlitePool, Transaction};

use crate::db::now_iso;
use crate::error::{ApiError, ApiResult};

use super::{content_hash, estimate_tokens};

fn canonical_json(value: &Value, out: &mut String) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => out.push_str(&n.to_string()),
        Value::String(s) => {
            out.push_str(&serde_json::to_string(s).unwrap_or_else(|_| "\"\"".to_string()));
        }
        Value::Array(items) => {
            out.push('[');
            for (index, item) in items.iter().enumerate() {
                if index > 0 {
                    out.push(',');
                }
                canonical_json(item, out);
            }
            out.push(']');
        }
        Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            out.push('{');
            for (index, key) in keys.iter().enumerate() {
                if index > 0 {
                    out.push(',');
                }
                out.push_str(&serde_json::to_string(key).unwrap_or_else(|_| "\"\"".to_string()));
                out.push(':');
                canonical_json(&map[*key], out);
            }
            out.push('}');
        }
    }
}

fn canonical_digest(core: &Value) -> String {
    let mut out = String::new();
    canonical_json(core, &mut out);
    super::sha256_hex_str(&out)
}

#[derive(Debug, Deserialize)]
struct CourseSnapshot {
    id: i64,
    course_uuid: String,
    name: String,
    #[serde(default)]
    category: Option<String>,
    #[serde(default)]
    description: Option<String>,
    #[serde(default)]
    sort_order: Option<i64>,
    #[serde(default)]
    status: Option<String>,
    #[serde(default)]
    owner_id: Option<i64>,
    #[serde(default)]
    created_at: Option<String>,
    #[serde(default)]
    updated_at: Option<String>,
}

#[derive(Debug, Deserialize)]
struct PointSnapshot {
    id: i64,
    course_id: i64,
    code: String,
    title: String,
    #[serde(default)]
    chapter_no: Option<i64>,
    #[serde(default)]
    sort_order: Option<i64>,
    #[serde(default)]
    group_label: Option<String>,
    #[serde(default)]
    status: Option<String>,
    #[serde(default)]
    created_at: Option<String>,
    #[serde(default)]
    updated_at: Option<String>,
}

#[derive(Debug, Deserialize)]
struct ChunkSnapshot {
    id: i64,
    #[serde(default)]
    title: Option<String>,
    content: String,
    #[serde(default)]
    content_hash: Option<String>,
    #[serde(default)]
    content_type: Option<String>,
    #[serde(default)]
    quality_status: Option<String>,
    #[serde(default)]
    status: Option<String>,
    #[serde(default)]
    token_count: Option<i64>,
    #[serde(default)]
    created_at: Option<String>,
    #[serde(default)]
    updated_at: Option<String>,
}

#[derive(Debug, Deserialize)]
struct ChunkKpSnapshot {
    id: i64,
    chunk_id: i64,
    kp_id: i64,
    #[serde(default)]
    relation_type: Option<String>,
    #[serde(default)]
    review_status: Option<String>,
    #[serde(default)]
    order_index: Option<i64>,
    #[serde(default)]
    created_at: Option<String>,
}

#[derive(Debug, Deserialize)]
struct RelationSnapshot {
    id: i64,
    source_kp_id: i64,
    target_kp_id: i64,
    #[serde(default)]
    relation_type: Option<String>,
    #[serde(default)]
    weight: Option<f64>,
    #[serde(default)]
    created_at: Option<String>,
}

struct CourseRow {
    id: i64,
    course_uuid: String,
    name: String,
    category: String,
    description: String,
    sort_order: i64,
    status: String,
    created_at: String,
    updated_at: String,
}

struct PointRow {
    id: i64,
    course_id: i64,
    code: String,
    title: String,
    chapter_no: i64,
    sort_order: i64,
    group_label: String,
    status: String,
    created_at: String,
    updated_at: String,
}

struct ChunkRow {
    id: i64,
    title: String,
    content: String,
    content_hash: String,
    content_type: String,
    quality_status: String,
    status: String,
    token_count: i64,
    created_at: String,
    updated_at: String,
}

struct ChunkKpRow {
    id: i64,
    chunk_id: i64,
    kp_id: i64,
    relation_type: String,
    review_status: String,
    order_index: i64,
    created_at: String,
}

struct RelationRow {
    id: i64,
    source_kp_id: i64,
    target_kp_id: i64,
    relation_type: String,
    weight: f64,
    created_at: String,
}

fn timestamp_or(value: Option<&str>, fallback: &str) -> String {
    match value {
        Some(v) if !v.trim().is_empty() => v.to_string(),
        _ => fallback.to_string(),
    }
}

fn map_db_error(err: sqlx::Error) -> ApiError {
    let text = err.to_string();
    if text.contains("UNIQUE") || text.contains("PRIMARY KEY") {
        ApiError::conflict("导入数据违反唯一约束")
    } else if text.contains("FOREIGN KEY") {
        ApiError::unprocessable("导入数据违反外键约束")
    } else {
        ApiError::from(err)
    }
}

fn parse_array<T: serde::de::DeserializeOwned>(value: &Value, key: &str) -> ApiResult<Vec<T>> {
    let raw = value.get(key).cloned().unwrap_or_else(|| json!([]));
    serde_json::from_value(raw)
        .map_err(|e| ApiError::unprocessable(format!("快照字段 {key} 格式无效：{e}")))
}

fn validate_snapshot(
    raw: &Value,
) -> ApiResult<(
    Vec<CourseRow>,
    Vec<PointRow>,
    Vec<ChunkRow>,
    Vec<ChunkKpRow>,
    Vec<RelationRow>,
)> {
    let version = raw.get("version").and_then(|v| v.as_i64()).unwrap_or(0);
    if version != 1 {
        return Err(ApiError::unprocessable(format!(
            "不支持的知识快照版本：{version}"
        )));
    }
    let now = now_iso();

    let courses: Vec<CourseSnapshot> = parse_array(raw, "courses")?;
    let points: Vec<PointSnapshot> = parse_array(raw, "knowledge_points")?;
    let chunks: Vec<ChunkSnapshot> = parse_array(raw, "knowledge_chunks")?;
    let chunk_kps: Vec<ChunkKpSnapshot> = parse_array(raw, "chunk_knowledge_points")?;
    let relations: Vec<RelationSnapshot> = parse_array(raw, "knowledge_point_relations")?;

    // Validate optional snapshot counts if present.
    if let Some(counts) = raw.get("counts").and_then(|v| v.as_object()) {
        let expected = [
            ("courses", courses.len()),
            ("knowledge_points", points.len()),
            ("knowledge_chunks", chunks.len()),
            ("chunk_knowledge_points", chunk_kps.len()),
            ("knowledge_point_relations", relations.len()),
        ];
        for (key, actual) in expected {
            if let Some(value) = counts.get(key).and_then(|v| v.as_i64()) {
                if value != actual as i64 {
                    return Err(ApiError::unprocessable(format!(
                        "快照计数不一致：{key} 声明 {value}，实际 {actual}"
                    )));
                }
            }
        }
    }

    // Courses.
    let mut course_rows: Vec<CourseRow> = Vec::with_capacity(courses.len());
    let mut course_ids: HashSet<i64> = HashSet::new();
    let mut course_uuids: HashSet<String> = HashSet::new();
    for course in courses {
        if course.id <= 0 || !course_ids.insert(course.id) {
            return Err(ApiError::unprocessable(format!(
                "课程 id 无效或重复：{}",
                course.id
            )));
        }
        let uuid = course.course_uuid.trim().to_string();
        if uuid.is_empty() || !course_uuids.insert(uuid.clone()) {
            return Err(ApiError::unprocessable(format!(
                "课程 uuid 为空或重复：{}",
                course.course_uuid
            )));
        }
        if course.name.trim().is_empty() {
            return Err(ApiError::unprocessable(format!(
                "课程 {} 名称为空",
                course.id
            )));
        }
        let status = course.status.unwrap_or_else(|| "draft".to_string());
        if !matches!(status.as_str(), "draft" | "published" | "archived") {
            return Err(ApiError::unprocessable(format!(
                "课程 {} 状态无效：{}",
                course.id, status
            )));
        }
        let _ = course.owner_id; // import maps the source owner to the current owner
        course_rows.push(CourseRow {
            id: course.id,
            course_uuid: uuid,
            name: course.name,
            category: course.category.unwrap_or_default(),
            description: course.description.unwrap_or_default(),
            sort_order: course.sort_order.unwrap_or(0),
            status,
            created_at: timestamp_or(course.created_at.as_deref(), &now),
            updated_at: timestamp_or(course.updated_at.as_deref(), &now),
        });
    }

    // Knowledge points.
    let mut point_rows: Vec<PointRow> = Vec::with_capacity(points.len());
    let mut point_ids: HashSet<i64> = HashSet::new();
    let mut point_codes: HashSet<(i64, String)> = HashSet::new();
    for point in points {
        if point.id <= 0 || !point_ids.insert(point.id) {
            return Err(ApiError::unprocessable(format!(
                "知识点 id 无效或重复：{}",
                point.id
            )));
        }
        if !course_ids.contains(&point.course_id) {
            return Err(ApiError::unprocessable(format!(
                "知识点 {} 引用了不存在的课程 {}",
                point.id, point.course_id
            )));
        }
        let code = point.code.trim().to_string();
        if code.is_empty() {
            return Err(ApiError::unprocessable(format!(
                "知识点 {} 编码为空",
                point.id
            )));
        }
        if point.title.trim().is_empty() {
            return Err(ApiError::unprocessable(format!(
                "知识点 {} 标题为空",
                point.id
            )));
        }
        if !point_codes.insert((point.course_id, code.clone())) {
            return Err(ApiError::unprocessable(format!(
                "课程 {} 下知识点编码重复：{}",
                point.course_id, code
            )));
        }
        let status = point.status.unwrap_or_else(|| "published".to_string());
        if !matches!(status.as_str(), "draft" | "published" | "archived") {
            return Err(ApiError::unprocessable(format!(
                "知识点 {} 状态无效：{}",
                point.id, status
            )));
        }
        point_rows.push(PointRow {
            id: point.id,
            course_id: point.course_id,
            code,
            title: point.title,
            chapter_no: point.chapter_no.unwrap_or(0),
            sort_order: point.sort_order.unwrap_or(0),
            group_label: point.group_label.unwrap_or_default(),
            status,
            created_at: timestamp_or(point.created_at.as_deref(), &now),
            updated_at: timestamp_or(point.updated_at.as_deref(), &now),
        });
    }

    // Knowledge chunks.
    let mut chunk_rows: Vec<ChunkRow> = Vec::with_capacity(chunks.len());
    let mut chunk_ids: HashSet<i64> = HashSet::new();
    let mut chunk_hashes: HashSet<String> = HashSet::new();
    for chunk in chunks {
        if chunk.id <= 0 || !chunk_ids.insert(chunk.id) {
            return Err(ApiError::unprocessable(format!(
                "知识内容 id 无效或重复：{}",
                chunk.id
            )));
        }
        if chunk.content.trim().is_empty() {
            return Err(ApiError::unprocessable(format!(
                "知识内容 {} 正文为空",
                chunk.id
            )));
        }
        let hash = match chunk.content_hash {
            Some(value) if !value.trim().is_empty() => value.trim().to_string(),
            _ => content_hash(&chunk.content),
        };
        if !chunk_hashes.insert(hash.clone()) {
            return Err(ApiError::unprocessable(format!(
                "知识内容 content_hash 重复：{}",
                chunk.id
            )));
        }
        let content_type = chunk.content_type.unwrap_or_else(|| "text".to_string());
        if !matches!(
            content_type.as_str(),
            "text" | "formula" | "example" | "reference"
        ) {
            return Err(ApiError::unprocessable(format!(
                "知识内容 {} content_type 无效：{}",
                chunk.id, content_type
            )));
        }
        let quality_status = chunk
            .quality_status
            .unwrap_or_else(|| "approved".to_string());
        if !matches!(quality_status.as_str(), "pending" | "approved" | "rejected") {
            return Err(ApiError::unprocessable(format!(
                "知识内容 {} quality_status 无效：{}",
                chunk.id, quality_status
            )));
        }
        let status = chunk.status.unwrap_or_else(|| "published".to_string());
        if !matches!(status.as_str(), "draft" | "published" | "archived") {
            return Err(ApiError::unprocessable(format!(
                "知识内容 {} 状态无效：{}",
                chunk.id, status
            )));
        }
        let token_count = chunk
            .token_count
            .filter(|v| *v > 0)
            .unwrap_or_else(|| estimate_tokens(&chunk.content));
        chunk_rows.push(ChunkRow {
            id: chunk.id,
            title: chunk.title.unwrap_or_default(),
            content: chunk.content,
            content_hash: hash,
            content_type,
            quality_status,
            status,
            token_count,
            created_at: timestamp_or(chunk.created_at.as_deref(), &now),
            updated_at: timestamp_or(chunk.updated_at.as_deref(), &now),
        });
    }

    // Chunk <-> point links.
    let mut chunk_kp_rows: Vec<ChunkKpRow> = Vec::with_capacity(chunk_kps.len());
    let mut link_ids: HashSet<i64> = HashSet::new();
    let mut link_pairs: HashSet<(i64, i64)> = HashSet::new();
    for link in chunk_kps {
        if link.id <= 0 || !link_ids.insert(link.id) {
            return Err(ApiError::unprocessable(format!(
                "关联 id 无效或重复：{}",
                link.id
            )));
        }
        if !chunk_ids.contains(&link.chunk_id) {
            return Err(ApiError::unprocessable(format!(
                "关联 {} 引用了不存在的知识内容 {}",
                link.id, link.chunk_id
            )));
        }
        if !point_ids.contains(&link.kp_id) {
            return Err(ApiError::unprocessable(format!(
                "关联 {} 引用了不存在的知识点 {}",
                link.id, link.kp_id
            )));
        }
        if !link_pairs.insert((link.chunk_id, link.kp_id)) {
            return Err(ApiError::unprocessable(format!(
                "知识内容 {} 与知识点 {} 的关联重复",
                link.chunk_id, link.kp_id
            )));
        }
        let relation_type = link.relation_type.unwrap_or_else(|| "core".to_string());
        if !matches!(
            relation_type.as_str(),
            "core" | "supplementary" | "reference"
        ) {
            return Err(ApiError::unprocessable(format!(
                "关联 {} relation_type 无效：{}",
                link.id, relation_type
            )));
        }
        let review_status = link.review_status.unwrap_or_else(|| "approved".to_string());
        if !matches!(review_status.as_str(), "pending" | "approved" | "rejected") {
            return Err(ApiError::unprocessable(format!(
                "关联 {} review_status 无效：{}",
                link.id, review_status
            )));
        }
        chunk_kp_rows.push(ChunkKpRow {
            id: link.id,
            chunk_id: link.chunk_id,
            kp_id: link.kp_id,
            relation_type,
            review_status,
            order_index: link.order_index.unwrap_or(0),
            created_at: timestamp_or(link.created_at.as_deref(), &now),
        });
    }

    // Knowledge point relations.
    let mut relation_rows: Vec<RelationRow> = Vec::with_capacity(relations.len());
    let mut relation_ids: HashSet<i64> = HashSet::new();
    let mut relation_keys: HashSet<(i64, i64, String)> = HashSet::new();
    for relation in relations {
        if relation.id <= 0 || !relation_ids.insert(relation.id) {
            return Err(ApiError::unprocessable(format!(
                "知识点关系 id 无效或重复：{}",
                relation.id
            )));
        }
        if !point_ids.contains(&relation.source_kp_id)
            || !point_ids.contains(&relation.target_kp_id)
        {
            return Err(ApiError::unprocessable(format!(
                "知识点关系 {} 引用了不存在的知识点",
                relation.id
            )));
        }
        if relation.source_kp_id == relation.target_kp_id {
            return Err(ApiError::unprocessable(format!(
                "知识点关系 {} 不能指向自身",
                relation.id
            )));
        }
        let relation_type = relation
            .relation_type
            .unwrap_or_else(|| "related".to_string());
        if !matches!(
            relation_type.as_str(),
            "prerequisite" | "related" | "extension"
        ) {
            return Err(ApiError::unprocessable(format!(
                "知识点关系 {} relation_type 无效：{}",
                relation.id, relation_type
            )));
        }
        if !relation_keys.insert((
            relation.source_kp_id,
            relation.target_kp_id,
            relation_type.clone(),
        )) {
            return Err(ApiError::unprocessable(format!(
                "知识点关系 {} 重复",
                relation.id
            )));
        }
        relation_rows.push(RelationRow {
            id: relation.id,
            source_kp_id: relation.source_kp_id,
            target_kp_id: relation.target_kp_id,
            relation_type,
            weight: relation.weight.unwrap_or(1.0),
            created_at: timestamp_or(relation.created_at.as_deref(), &now),
        });
    }

    Ok((
        course_rows,
        point_rows,
        chunk_rows,
        chunk_kp_rows,
        relation_rows,
    ))
}

async fn existing_knowledge_counts(pool: &SqlitePool) -> ApiResult<Vec<(&'static str, i64)>> {
    let tables = [
        "courses",
        "knowledge_points",
        "knowledge_chunks",
        "chunk_knowledge_points",
        "knowledge_point_relations",
    ];
    let mut result = Vec::with_capacity(tables.len());
    for table in tables {
        let count: i64 = sqlx::query_scalar(&format!("SELECT COUNT(*) FROM {table}"))
            .fetch_one(pool)
            .await?;
        result.push((table, count));
    }
    Ok(result)
}

async fn resolve_owner(
    pool: &SqlitePool,
    owner_email: Option<&str>,
) -> ApiResult<(i64, String, String)> {
    if let Some(email) = owner_email.map(|s| s.trim()).filter(|s| !s.is_empty()) {
        let row: Option<(i64, String, String)> =
            sqlx::query_as("SELECT id, email, role FROM users WHERE email = ? COLLATE NOCASE")
                .bind(email)
                .fetch_optional(pool)
                .await?;
        return row
            .ok_or_else(|| ApiError::unprocessable(format!("指定的课程负责人不存在：{email}")));
    }
    let row: Option<(i64, String, String)> = sqlx::query_as(
        "SELECT id, email, role FROM users WHERE role = 'admin' ORDER BY CASE WHEN is_active = 1 THEN 0 ELSE 1 END, id LIMIT 1",
    )
    .fetch_optional(pool)
    .await?;
    row.ok_or_else(|| {
        ApiError::unprocessable(
            "未找到管理员用户，无法映射课程负责人；请先创建管理员或指定 owner email",
        )
    })
}

async fn insert_rows(
    tx: &mut Transaction<'_, Sqlite>,
    owner_id: i64,
    courses: &[CourseRow],
    points: &[PointRow],
    chunks: &[ChunkRow],
    links: &[ChunkKpRow],
    relations: &[RelationRow],
) -> ApiResult<()> {
    for course in courses {
        sqlx::query(
            "INSERT INTO courses(id, course_uuid, name, category, description, sort_order, status, owner_id, created_at, updated_at) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(course.id)
        .bind(&course.course_uuid)
        .bind(&course.name)
        .bind(&course.category)
        .bind(&course.description)
        .bind(course.sort_order)
        .bind(&course.status)
        .bind(owner_id)
        .bind(&course.created_at)
        .bind(&course.updated_at)
        .execute(&mut **tx)
        .await
        .map_err(map_db_error)?;
    }
    for point in points {
        sqlx::query(
            "INSERT INTO knowledge_points(id, course_id, code, title, chapter_no, sort_order, group_label, status, created_at, updated_at) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(point.id)
        .bind(point.course_id)
        .bind(&point.code)
        .bind(&point.title)
        .bind(point.chapter_no)
        .bind(point.sort_order)
        .bind(&point.group_label)
        .bind(&point.status)
        .bind(&point.created_at)
        .bind(&point.updated_at)
        .execute(&mut **tx)
        .await
        .map_err(map_db_error)?;
    }
    for chunk in chunks {
        sqlx::query(
            "INSERT INTO knowledge_chunks(id, title, content, content_hash, content_type, quality_status, status, token_count, created_at, updated_at) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(chunk.id)
        .bind(&chunk.title)
        .bind(&chunk.content)
        .bind(&chunk.content_hash)
        .bind(&chunk.content_type)
        .bind(&chunk.quality_status)
        .bind(&chunk.status)
        .bind(chunk.token_count)
        .bind(&chunk.created_at)
        .bind(&chunk.updated_at)
        .execute(&mut **tx)
        .await
        .map_err(map_db_error)?;
    }
    for link in links {
        sqlx::query(
            "INSERT INTO chunk_knowledge_points(id, chunk_id, kp_id, relation_type, review_status, order_index, created_at) \
             VALUES (?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(link.id)
        .bind(link.chunk_id)
        .bind(link.kp_id)
        .bind(&link.relation_type)
        .bind(&link.review_status)
        .bind(link.order_index)
        .bind(&link.created_at)
        .execute(&mut **tx)
        .await
        .map_err(map_db_error)?;
    }
    for relation in relations {
        sqlx::query(
            "INSERT INTO knowledge_point_relations(id, source_kp_id, target_kp_id, relation_type, weight, created_at) \
             VALUES (?, ?, ?, ?, ?, ?)",
        )
        .bind(relation.id)
        .bind(relation.source_kp_id)
        .bind(relation.target_kp_id)
        .bind(&relation.relation_type)
        .bind(relation.weight)
        .bind(&relation.created_at)
        .execute(&mut **tx)
        .await
        .map_err(map_db_error)?;
    }
    Ok(())
}

pub async fn import_snapshot(
    pool: &SqlitePool,
    path: &str,
    owner_email: Option<&str>,
) -> ApiResult<Value> {
    if path.trim().is_empty() {
        return Err(ApiError::bad_request("缺少知识快照文件路径"));
    }
    let text = std::fs::read_to_string(path)
        .map_err(|e| ApiError::bad_request(format!("无法读取知识快照文件：{e}")))?;
    let raw: Value = serde_json::from_str(&text)
        .map_err(|e| ApiError::unprocessable(format!("知识快照 JSON 解析失败：{e}")))?;
    if !raw.is_object() {
        return Err(ApiError::unprocessable("知识快照必须是 JSON 对象"));
    }

    let core = json!({
        "courses": raw.get("courses").cloned().unwrap_or_else(|| json!([])),
        "knowledge_points": raw.get("knowledge_points").cloned().unwrap_or_else(|| json!([])),
        "knowledge_chunks": raw.get("knowledge_chunks").cloned().unwrap_or_else(|| json!([])),
        "chunk_knowledge_points": raw.get("chunk_knowledge_points").cloned().unwrap_or_else(|| json!([])),
        "knowledge_point_relations": raw.get("knowledge_point_relations").cloned().unwrap_or_else(|| json!([])),
    });
    let computed_digest = canonical_digest(&core);
    let provided_digest = raw
        .get("digest")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let verified_digest = match &provided_digest {
        Some(value) => {
            if !value.eq_ignore_ascii_case(&computed_digest) {
                return Err(ApiError::unprocessable(
                    "知识快照摘要校验失败（digest 不匹配）",
                ));
            }
            true
        }
        None => false,
    };

    let (courses, points, chunks, links, relations) = validate_snapshot(&raw)?;

    let counts_before = existing_knowledge_counts(pool).await?;
    if let Some((table, count)) = counts_before.iter().find(|(_, count)| *count > 0) {
        return Err(ApiError::conflict(format!(
            "目标数据库的 {table} 表已有 {count} 条数据，拒绝隐式合并导入"
        )));
    }

    let (owner_id, owner_email_resolved, owner_role) = resolve_owner(pool, owner_email).await?;

    let mut tx = pool.begin().await?;
    for table in [
        "courses",
        "knowledge_points",
        "knowledge_chunks",
        "chunk_knowledge_points",
        "knowledge_point_relations",
    ] {
        let sql = format!("SELECT COUNT(*) FROM {table}");
        let count: i64 = sqlx::query_scalar(&sql).fetch_one(&mut *tx).await?;
        if count > 0 {
            return Err(ApiError::conflict(format!(
                "目标数据库的 {table} 表非空，拒绝隐式合并导入"
            )));
        }
    }
    insert_rows(
        &mut tx, owner_id, &courses, &points, &chunks, &links, &relations,
    )
    .await?;

    // Post-insert validation: counts + foreign keys.
    let expected = [
        ("courses", courses.len()),
        ("knowledge_points", points.len()),
        ("knowledge_chunks", chunks.len()),
        ("chunk_knowledge_points", links.len()),
        ("knowledge_point_relations", relations.len()),
    ];
    for (table, want) in expected {
        let sql = format!("SELECT COUNT(*) FROM {table}");
        let actual: i64 = sqlx::query_scalar(&sql).fetch_one(&mut *tx).await?;
        if actual != want as i64 {
            return Err(ApiError::internal(format!(
                "导入计数校验失败：{table} 期望 {want}，实际 {actual}"
            )));
        }
    }
    let fk_rows = sqlx::query("PRAGMA foreign_key_check")
        .fetch_all(&mut *tx)
        .await?;
    if !fk_rows.is_empty() {
        return Err(ApiError::unprocessable("导入后外键校验失败"));
    }
    tx.commit().await?;

    let mut counts = Map::new();
    counts.insert("courses".to_string(), json!(courses.len()));
    counts.insert("knowledge_points".to_string(), json!(points.len()));
    counts.insert("knowledge_chunks".to_string(), json!(chunks.len()));
    counts.insert("chunk_knowledge_points".to_string(), json!(links.len()));
    counts.insert(
        "knowledge_point_relations".to_string(),
        json!(relations.len()),
    );

    Ok(json!({
        "ok": true,
        "version": 1,
        "snapshot_digest": computed_digest,
        "verified_digest": verified_digest,
        "owner": {
            "id": owner_id,
            "email": owner_email_resolved,
            "role": owner_role,
        },
        "counts": counts,
        "checks": {
            "existing_knowledge_tables_empty": true,
            "foreign_keys_ok": true,
            "counts_match": true,
            "duplicates_ok": true,
            "snapshot_digest_present": provided_digest.is_some(),
        },
    }))
}
