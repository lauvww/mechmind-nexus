use std::env;

use crate::app::{serve, AppState};
use crate::config::Config;
use crate::db;
use crate::error::ApiResult;

pub async fn run() -> ApiResult<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info")),
        )
        .init();
    let args: Vec<String> = env::args().skip(1).collect();
    let command = args.first().map(|s| s.as_str()).unwrap_or("serve");
    if command == "--healthcheck" || command == "healthcheck" {
        let ok = reqwest::get("http://127.0.0.1:8000/api/health")
            .await
            .map(|r| r.status().is_success())
            .unwrap_or(false);
        return if ok {
            Ok(())
        } else {
            Err(crate::error::ApiError::service_unavailable(
                "healthcheck failed",
            ))
        };
    }
    let config = Config::from_env().map_err(crate::error::ApiError::bad_request)?;
    match command {
        "serve" => {
            let pool = db::connect_and_init(&config).await?;
            let state = AppState::new(pool, config).await?;
            serve(state).await
        }
        "db-init" => {
            let _pool = db::connect_and_init(&config).await?;
            println!("database initialized: {}", config.db_path.display());
            Ok(())
        }
        "admin-init" => {
            let pool = db::connect_and_init(&config).await?;
            let id = crate::auth::users::ensure_seed_admin(
                &pool,
                &config.admin_email,
                &config.admin_username,
                &config.admin_password,
            )
            .await?;
            match id {
                Some(id) => println!("admin created: id={id}"),
                None => println!("admin already exists; no changes"),
            }
            Ok(())
        }
        "user-create" => {
            let email = args
                .get(1)
                .map(|s| s.as_str())
                .unwrap_or("")
                .trim()
                .to_lowercase();
            let username = args
                .get(2)
                .map(|s| s.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            let password = args.get(3).map(|s| s.as_str()).unwrap_or("");
            let role = args.get(4).map(|s| s.as_str()).unwrap_or("teacher");
            if email.is_empty() || username.is_empty() || password.is_empty() {
                return Err(crate::error::ApiError::bad_request(
                    "usage: user-create <email> <username> <password> [teacher|student|admin]",
                ));
            }
            if !matches!(role, "teacher" | "student" | "admin") {
                return Err(crate::error::ApiError::bad_request(
                    "role must be teacher/student/admin",
                ));
            }
            let pool = db::connect_and_init(&config).await?;
            let hash = crate::auth::users::hash_password(password)?;
            let now = db::now_iso();
            let existing: Option<(i64,)> =
                sqlx::query_as("SELECT id FROM users WHERE email = ? COLLATE NOCASE OR username = ? COLLATE NOCASE LIMIT 1")
                    .bind(&email)
                    .bind(&username)
                    .fetch_optional(&pool)
                    .await?;
            if let Some((id,)) = existing {
                sqlx::query("UPDATE users SET email = ?, username = ?, password_hash = ?, role = ?, is_active = 1, token_version = token_version + 1, updated_at = ? WHERE id = ?")
                    .bind(&email)
                    .bind(&username)
                    .bind(&hash)
                    .bind(role)
                    .bind(&now)
                    .bind(id)
                    .execute(&pool)
                    .await?;
                println!("user updated: id={id} username={username} role={role}");
            } else {
                let res = sqlx::query(
                    "INSERT INTO users(email, username, password_hash, role, is_active, token_version, avatar, bio, created_at, updated_at) VALUES (?, ?, ?, ?, 1, 0, '', '', ?, ?)",
                )
                .bind(&email)
                .bind(&username)
                .bind(&hash)
                .bind(role)
                .bind(&now)
                .bind(&now)
                .execute(&pool)
                .await?;
                println!(
                    "user created: id={} username={username} role={role}",
                    res.last_insert_rowid()
                );
            }
            Ok(())
        }
        "knowledge-import" => {
            let path = args.get(1).map(|s| s.as_str()).unwrap_or("");
            let pool = db::connect_and_init(&config).await?;
            let report = crate::knowledge::import::import_snapshot(
                &pool,
                path,
                args.get(2).map(|s| s.as_str()),
            )
            .await?;
            println!(
                "{}",
                serde_json::to_string_pretty(&report).unwrap_or_default()
            );
            Ok(())
        }
        "index-build" => {
            let pool = db::connect_and_init(&config).await?;
            let rebuild = args.iter().any(|a| a == "--rebuild");
            let report = crate::knowledge::index::build_all(&pool, &config, rebuild).await?;
            println!(
                "{}",
                serde_json::to_string_pretty(&report).unwrap_or_default()
            );
            Ok(())
        }
        "assets-import" => {
            let pool = db::connect_and_init(&config).await?;
            let admin_id: Option<i64> =
                sqlx::query_scalar("SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1")
                    .fetch_optional(&pool)
                    .await?;
            let report = crate::assets::import_seed_assets(&pool, &config, admin_id).await?;
            println!(
                "{}",
                serde_json::to_string_pretty(&report).unwrap_or_default()
            );
            Ok(())
        }
        "help" | "--help" | "-h" => {
            println!("usage: mechmind-backend <serve|db-init|admin-init|user-create <email> <username> <password> [role]|knowledge-import <snapshot.json> [owner-email]|index-build [--rebuild]|assets-import>");
            Ok(())
        }
        other => Err(crate::error::ApiError::bad_request(format!(
            "unknown command: {other}"
        ))),
    }
}
