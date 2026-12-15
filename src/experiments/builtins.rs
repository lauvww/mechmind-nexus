use std::path::Path;

use serde_json::{json, Value};
use sqlx::SqlitePool;

use crate::error::{ApiError, ApiResult};
use crate::experiments::config::{is_difficulty, is_experiment_type, normalize_config};
use crate::experiments::validate_config_for_asset;

pub async fn seed_builtin_experiments(
    pool: &SqlitePool,
    assets_dir: &Path,
    _upload_dir: &Path,
    admin_id: Option<i64>,
) -> ApiResult<Value> {
    let experiments_dir = assets_dir.join("experiments");
    let mut errors: Vec<String> = Vec::new();
    let mut files: Vec<std::path::PathBuf> = Vec::new();
    match tokio::fs::read_dir(&experiments_dir).await {
        Ok(mut reader) => {
            while let Some(entry) = reader
                .next_entry()
                .await
                .map_err(|e| ApiError::internal(format!("读取内置实验目录失败：{e}")))?
            {
                let path = entry.path();
                if path.extension().and_then(|e| e.to_str()) == Some("json") {
                    files.push(path);
                }
            }
        }
        Err(e) => {
            return Ok(json!({
                "total": 0,
                "created": 0,
                "skipped": 0,
                "failed": 0,
                "errors": [format!("无法读取内置实验目录 {}：{e}", experiments_dir.display())],
            }));
        }
    }
    files.sort();

    let mut total = 0i64;
    let mut created = 0i64;
    let mut updated = 0i64;
    let mut skipped = 0i64;
    let mut failed = 0i64;
    for path in files {
        total += 1;
        let file_name = path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("unknown.json")
            .to_string();
        let text = match tokio::fs::read_to_string(&path).await {
            Ok(text) => text,
            Err(e) => {
                failed += 1;
                errors.push(format!("{file_name}：读取失败：{e}"));
                continue;
            }
        };
        let doc: Value = match serde_json::from_str(&text) {
            Ok(value) => value,
            Err(e) => {
                failed += 1;
                errors.push(format!("{file_name}：JSON 解析失败：{e}"));
                continue;
            }
        };
        let Some(obj) = doc.as_object() else {
            failed += 1;
            errors.push(format!("{file_name}：必须是 JSON 对象"));
            continue;
        };
        let Some(asset_name) = obj
            .get("asset_name")
            .and_then(|v| v.as_str())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
        else {
            failed += 1;
            errors.push(format!("{file_name}：缺少 asset_name"));
            continue;
        };
        let Some(title) = obj
            .get("title")
            .and_then(|v| v.as_str())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
        else {
            failed += 1;
            errors.push(format!("{file_name}：缺少 title"));
            continue;
        };
        let Some(description) = obj.get("description").and_then(|v| v.as_str()) else {
            failed += 1;
            errors.push(format!("{file_name}：缺少 description"));
            continue;
        };
        let Some(experiment_type) = obj.get("experiment_type").and_then(|v| v.as_str()) else {
            failed += 1;
            errors.push(format!("{file_name}：缺少 experiment_type"));
            continue;
        };
        if !is_experiment_type(experiment_type) {
            failed += 1;
            errors.push(format!("{file_name}：experiment_type 无效"));
            continue;
        }
        let Some(config_value) = obj.get("config").filter(|v| v.is_object()) else {
            failed += 1;
            errors.push(format!("{file_name}：缺少 config 对象"));
            continue;
        };
        let difficulty = obj
            .get("difficulty")
            .and_then(|v| v.as_str())
            .filter(|d| is_difficulty(d))
            .or_else(|| {
                config_value
                    .get("difficulty")
                    .and_then(|v| v.as_str())
                    .filter(|d| is_difficulty(d))
            })
            .unwrap_or("basic")
            .to_string();

        let asset_row: Option<(i64,)> =
            sqlx::query_as("SELECT id FROM assets WHERE name = ? ORDER BY id LIMIT 1")
                .bind(&asset_name)
                .fetch_optional(pool)
                .await?;
        let Some((asset_id,)) = asset_row else {
            failed += 1;
            errors.push(format!("{file_name}：未找到资产「{asset_name}」"));
            continue;
        };

        let existing: Option<(i64, String)> = sqlx::query_as(
            "SELECT id, config_json FROM experiments WHERE title = ? ORDER BY id LIMIT 1",
        )
        .bind(&title)
        .fetch_optional(pool)
        .await?;

        let normalized =
            match normalize_config(asset_id, experiment_type, &difficulty, config_value) {
                Ok(value) => value,
                Err(message) => {
                    failed += 1;
                    errors.push(format!("{file_name}：{message}"));
                    continue;
                }
            };
        let report =
            validate_config_for_asset(pool, assets_dir, &normalized, asset_id, true).await?;
        let valid = report
            .get("valid")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        if !valid {
            let messages: Vec<String> = report
                .get("errors")
                .and_then(|v| v.as_array())
                .map(|arr| {
                    arr.iter()
                        .filter_map(|v| v.as_str().map(|s| s.to_string()))
                        .collect()
                })
                .unwrap_or_default();
            failed += 1;
            errors.push(format!("{file_name}：{}", messages.join("；")));
            continue;
        }
        let config_json = normalized.to_string();
        let now = crate::db::now_iso();
        if let Some((existing_id, old_config_json)) = existing {
            // 比较时忽略 guide（历史记录有教学文案、当前种子只有可选 goal）与由
            // normalize_config 注入的 difficulty/experiment_type（外层字段已有）。
            let strip = |value: &str| -> Option<Value> {
                let mut parsed: Value = serde_json::from_str(value).ok()?;
                let obj = parsed.as_object_mut()?;
                obj.remove("guide");
                obj.remove("difficulty");
                obj.remove("experiment_type");
                Some(parsed)
            };
            let same = match (strip(&old_config_json), strip(&config_json)) {
                (Some(old), Some(new)) => old == new,
                _ => false,
            };
            if same {
                skipped += 1;
                continue;
            }
            sqlx::query(
                "UPDATE experiments SET asset_id = ?, description = ?, experiment_type = ?, \
                 difficulty = ?, config_json = ?, updated_at = ? WHERE id = ?",
            )
            .bind(asset_id)
            .bind(description)
            .bind(experiment_type)
            .bind(&difficulty)
            .bind(&config_json)
            .bind(&now)
            .bind(existing_id)
            .execute(pool)
            .await?;
            // 教学关联/知识点关联按实验 id 保留，只刷新配置正文。
            let kp_row: Option<(i64,)> = sqlx::query_as(
                "SELECT kp_id FROM asset_teaching_links WHERE asset_id = ? \
                 ORDER BY CASE display_role WHEN 'primary' THEN 0 WHEN 'supplementary' THEN 1 ELSE 2 END, \
                 display_order, id LIMIT 1",
            )
            .bind(asset_id)
            .fetch_optional(pool)
            .await?;
            if let Some((kp_id,)) = kp_row {
                sqlx::query(
                    "INSERT OR IGNORE INTO experiment_knowledge_points(experiment_id, kp_id, display_order, learning_note) \
                     VALUES (?, ?, 10, '')",
                )
                .bind(existing_id)
                .bind(kp_id)
                .execute(pool)
                .await?;
                sqlx::query(
                    "INSERT OR IGNORE INTO kp_experiment_links(kp_id, experiment_id, display_order, learning_note) \
                     VALUES (?, ?, 10, '')",
                )
                .bind(kp_id)
                .bind(existing_id)
                .execute(pool)
                .await?;
            }
            updated += 1;
            continue;
        }
        let res = sqlx::query(
            "INSERT INTO experiments(asset_id, title, description, experiment_type, difficulty, \
             config_version, config_json, status, created_by, created_at, updated_at, published_at) \
             VALUES (?, ?, ?, ?, ?, 1, ?, 'published', ?, ?, ?, ?)",
        )
        .bind(asset_id)
        .bind(&title)
        .bind(description)
        .bind(experiment_type)
        .bind(&difficulty)
        .bind(&config_json)
        .bind(admin_id)
        .bind(&now)
        .bind(&now)
        .bind(&now)
        .execute(pool)
        .await?;
        let experiment_id = res.last_insert_rowid();
        let kp_row: Option<(i64,)> = sqlx::query_as(
            "SELECT kp_id FROM asset_teaching_links WHERE asset_id = ? \
             ORDER BY CASE display_role WHEN 'primary' THEN 0 WHEN 'supplementary' THEN 1 ELSE 2 END, \
             display_order, id LIMIT 1",
        )
        .bind(asset_id)
        .fetch_optional(pool)
        .await?;
        if let Some((kp_id,)) = kp_row {
            sqlx::query(
                "INSERT OR IGNORE INTO experiment_knowledge_points(experiment_id, kp_id, display_order, learning_note) \
                 VALUES (?, ?, 10, '')",
            )
            .bind(experiment_id)
            .bind(kp_id)
            .execute(pool)
            .await?;
            sqlx::query(
                "INSERT OR IGNORE INTO kp_experiment_links(kp_id, experiment_id, display_order, learning_note) \
                 VALUES (?, ?, 10, '')",
            )
            .bind(kp_id)
            .bind(experiment_id)
            .execute(pool)
            .await?;
        }
        created += 1;
    }

    Ok(json!({
        "total": total,
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "errors": errors,
    }))
}
