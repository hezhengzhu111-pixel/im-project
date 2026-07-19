use axum::http::HeaderValue;
use axum::{routing::get, Router};
use std::sync::Arc;
use tokio::net::TcpListener;
use tower_http::cors::{AllowOrigin, CorsLayer};
use tracing_subscriber::{layer::SubscriberExt, util::SubscriberInitExt};

mod auth;
mod config;
mod error;
mod handlers;
mod internal_client;
mod routes;

use config::AppConfig;

#[derive(Clone)]
pub struct AppState {
    pub config: Arc<AppConfig>,
    pub user_db: sqlx::MySqlPool,
    pub group_db: sqlx::MySqlPool,
    pub file_db: sqlx::MySqlPool,
    pub im_server_db: sqlx::MySqlPool,
    pub redis: redis::aio::ConnectionManager,
    pub http: reqwest::Client,
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::registry()
        .with(tracing_subscriber::EnvFilter::new(
            std::env::var("RUST_LOG").unwrap_or_else(|_| "info".into()),
        ))
        .with(tracing_subscriber::fmt::layer())
        .init();

    let config = AppConfig::from_env();
    let warnings = config.validate()?;
    for warning in warnings {
        tracing::warn!("{}", warning);
    }
    tracing::info!("Admin server starting on port {}", config.port);

    let user_db = sqlx::mysql::MySqlPoolOptions::new()
        .max_connections(config.db_max_connections)
        .connect(&config.user_db_url)
        .await?;
    let group_db = sqlx::mysql::MySqlPoolOptions::new()
        .max_connections(config.db_max_connections)
        .connect(&config.group_db_url)
        .await?;
    let file_db = sqlx::mysql::MySqlPoolOptions::new()
        .max_connections(config.db_max_connections)
        .connect(&config.file_db_url)
        .await?;
    let im_server_db = sqlx::mysql::MySqlPoolOptions::new()
        .max_connections(config.db_max_connections)
        .connect(&config.im_server_db_url)
        .await?;
    tracing::info!("Database pools connected");

    let redis_client = redis::Client::open(config.redis_url.clone())?;
    let redis = redis::aio::ConnectionManager::new(redis_client).await?;
    tracing::info!("Redis connected");

    let http = reqwest::Client::new();

    let state = AppState {
        config: Arc::new(config),
        user_db,
        group_db,
        file_db,
        im_server_db,
        redis,
        http,
    };

    let port = state.config.port;
    let bind_addr = state.config.bind_addr.clone();
    let cors = build_cors_layer(&state.config.allowed_origins);

    let admin_routes = routes::admin::admin_routes().layer(axum::middleware::from_fn_with_state(
        auth::AdminAuthState::from_app(&state),
        auth::require_admin_auth,
    ));

    let app = Router::new()
        .route("/health", get(handlers::health::health_check))
        .route("/ready", get(handlers::health::ready_check))
        .merge(admin_routes)
        .with_state(state)
        .layer(tower_http::trace::TraceLayer::new_for_http())
        .layer(cors);

    let addr = format!("{}:{}", bind_addr, port);
    let listener = TcpListener::bind(&addr).await?;
    tracing::info!("Admin server listening on {}", addr);

    axum::serve(listener, app).await?;

    Ok(())
}

fn build_cors_layer(allowed_origins: &[String]) -> CorsLayer {
    let origins: Vec<HeaderValue> = allowed_origins
        .iter()
        .filter_map(|origin| match HeaderValue::from_str(origin) {
            Ok(header_value) => Some(header_value),
            Err(error) => {
                tracing::warn!(origin = %origin, error = %error, "skipping invalid CORS origin");
                None
            }
        })
        .collect();

    CorsLayer::new()
        .allow_origin(AllowOrigin::list(origins))
        .allow_methods([
            axum::http::Method::GET,
            axum::http::Method::POST,
            axum::http::Method::PUT,
            axum::http::Method::DELETE,
            axum::http::Method::PATCH,
            axum::http::Method::OPTIONS,
        ])
        .allow_headers([
            axum::http::header::ACCEPT,
            axum::http::header::AUTHORIZATION,
            axum::http::header::CONTENT_TYPE,
            axum::http::HeaderName::from_static("x-requested-with"),
        ])
}
