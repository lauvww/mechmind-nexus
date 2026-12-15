pub mod app;
pub mod assets;
pub mod auth;
pub mod cli;
pub mod config;
pub mod courses;
pub mod db;
pub mod error;
pub mod experiments;
pub mod files;
pub mod infra;
pub mod knowledge;
pub mod learning;
pub mod resources;
pub mod teaching;

pub use db::now_iso;

#[tokio::main]
async fn main() {
    if let Err(err) = cli::run().await {
        eprintln!("error: {err}");
        std::process::exit(1);
    }
}
