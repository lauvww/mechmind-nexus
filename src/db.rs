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

pub fn now_iso() -> String {
    chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Millis, true)
}
