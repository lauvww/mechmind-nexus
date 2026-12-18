use std::str::FromStr;
use std::time::Duration;

use sqlx::sqlite::{SqliteConnectOptions, SqliteJournalMode, SqlitePoolOptions, SqliteSynchronous};
use sqlx::SqlitePool;

use crate::config::Config;
use crate::error::{ApiError, ApiResult};

pub type Db = SqlitePool;

pub async fn connect(config: &Config) -> ApiResult<Db> {
    if let Some(parent) = config.db_path.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)
                .map_err(|e| ApiError::internal(format!("无法创建数据库目录：{e}")))?;
        }
    }
    let options = SqliteConnectOptions::from_str(&format!("sqlite://{}", config.db_path.display()))
        .map_err(|e| ApiError::internal(format!("数据库路径无效：{e}")))?
        .create_if_missing(true)
        .journal_mode(SqliteJournalMode::Wal)
        .synchronous(SqliteSynchronous::Normal)
        .foreign_keys(true)
        .busy_timeout(Duration::from_secs(10));
    let pool = SqlitePoolOptions::new()
        .max_connections(8)
        .connect_with(options)
        .await
        .map_err(|e| ApiError::internal(format!("连接数据库失败：{e}")))?;
    Ok(pool)
}

pub async fn init_schema(pool: &Db) -> ApiResult<()> {
    let sql = include_str!("../data/schema.sql");
    sqlx::raw_sql(sql)
        .execute(pool)
        .await
        .map_err(|e| ApiError::internal(format!("初始化数据库结构失败：{e}")))?;
    // Existing databases from earlier builds: add columns introduced later and
    // merge the duplicate experiment<->knowledge-point relation table.
    add_column_if_missing(
        pool,
        "teaching_tasks",
        "total_points",
        "REAL NOT NULL DEFAULT 100",
    )
    .await?;
    add_column_if_missing(
        pool,
        "teaching_tasks",
        "rubric_json",
        "TEXT NOT NULL DEFAULT '[]'",
    )
    .await?;
    add_column_if_missing(
        pool,
        "teaching_tasks",
        "allow_resubmission",
        "INTEGER NOT NULL DEFAULT 0",
    )
    .await?;
    add_column_if_missing(pool, "task_quiz_items", "points", "REAL NOT NULL DEFAULT 1").await?;
    let has_legacy_links: (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'kp_experiment_links'",
    )
    .fetch_one(pool)
    .await?;
    if has_legacy_links.0 > 0 {
        sqlx::raw_sql(
            "INSERT OR IGNORE INTO experiment_knowledge_points(experiment_id, kp_id, display_order, learning_note) \
             SELECT experiment_id, kp_id, display_order, learning_note FROM kp_experiment_links; \
             DROP TABLE kp_experiment_links;",
        )
        .execute(pool)
        .await
        .map_err(|e| ApiError::internal(format!("合并虚拟实验知识点关联表失败：{e}")))?;
    }
    sqlx::query("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (1, ?)")
        .bind(now_iso())
        .execute(pool)
        .await?;
    Ok(())
}

pub async fn connect_and_init(config: &Config) -> ApiResult<Db> {
    let pool = connect(config).await?;
    init_schema(&pool).await?;
    Ok(pool)
}

async fn add_column_if_missing(
    pool: &Db,
    table: &str,
    column: &str,
    definition: &str,
) -> ApiResult<()> {
    let columns: Vec<(String,)> = sqlx::query_as(&format!("PRAGMA table_info({table})"))
        .fetch_all(pool)
        .await?
        .into_iter()
        .map(|row: (i64, String, String, i64, Option<String>, i64)| (row.1,))
        .collect();
    if columns.iter().any(|(name,)| name == column) {
        return Ok(());
    }
    sqlx::query(&format!(
        "ALTER TABLE {table} ADD COLUMN {column} {definition}"
    ))
    .execute(pool)
    .await
    .map_err(|e| ApiError::internal(format!("为 {table} 增加列 {column} 失败：{e}")))?;
    Ok(())
}

pub fn now_iso() -> String {
    chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Millis, true)
}
