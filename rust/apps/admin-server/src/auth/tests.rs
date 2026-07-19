use axum::{
    body::Body,
    extract::Extension,
    http::{Request, StatusCode},
    response::IntoResponse,
    routing::get,
    Json, Router,
};
use chrono::{Duration, Utc};
use jsonwebtoken::{encode, EncodingKey, Header};
use serde_json::json;
use tower::ServiceExt;

use crate::auth::{require_admin_auth, AdminAuthState, AdminClaims, AdminIdentity};
use crate::config::AppConfig;

const TEST_JWT_SECRET: &str = "test-jwt-secret-must-be-at-least-32-bytes-long";

fn test_config() -> AppConfig {
    AppConfig {
        env: "local".to_string(),
        port: 9090,
        bind_addr: "127.0.0.1".to_string(),
        allowed_origins: vec![],
        user_db_url: String::new(),
        group_db_url: String::new(),
        file_db_url: String::new(),
        im_server_db_url: String::new(),
        db_max_connections: 1,
        redis_url: String::new(),
        jwt_secret: TEST_JWT_SECRET.to_string(),
        jwt_expiration_ms: 86_400_000,
        api_server_url: String::new(),
        im_server_url: String::new(),
        internal_secret: String::new(),
        route_users_key: String::new(),
        server_registry_key_prefix: String::new(),
    }
}

fn admin_router() -> Router {
    Router::new()
        .route("/api/admin/protected", get(protected_handler))
        .layer(axum::middleware::from_fn_with_state(
            AdminAuthState::without_revocation_store(test_config()),
            require_admin_auth,
        ))
}

async fn protected_handler(Extension(identity): Extension<AdminIdentity>) -> impl IntoResponse {
    Json(json!({
        "admin_id": identity.admin_id,
        "username": identity.username,
        "roles": identity.roles,
        "jti": identity.jti,
    }))
}

fn make_token(claims: AdminClaims) -> String {
    encode(
        &Header::default(),
        &claims,
        &EncodingKey::from_secret(TEST_JWT_SECRET.as_bytes()),
    )
    .expect("test token encoding must succeed")
}

fn valid_claims() -> AdminClaims {
    let now = Utc::now();
    AdminClaims {
        admin_id: 1,
        username: "admin".to_string(),
        roles: vec!["super".to_string()],
        iat: now.timestamp() as usize,
        exp: (now + Duration::hours(1)).timestamp() as usize,
        jti: "test-jti".to_string(),
    }
}

#[tokio::test]
async fn missing_authorization_returns_401() {
    let app = admin_router();
    let response = app
        .oneshot(
            Request::builder()
                .uri("/api/admin/protected")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn invalid_bearer_token_returns_401() {
    let app = admin_router();
    let response = app
        .oneshot(
            Request::builder()
                .uri("/api/admin/protected")
                .header("Authorization", "Bearer invalid-token")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn expired_token_returns_401() {
    let app = admin_router();
    let now = Utc::now();
    let claims = AdminClaims {
        admin_id: 1,
        username: "admin".to_string(),
        roles: vec!["super".to_string()],
        iat: (now - Duration::hours(2)).timestamp() as usize,
        exp: (now - Duration::hours(1)).timestamp() as usize,
        jti: "expired-jti".to_string(),
    };
    let token = make_token(claims);

    let response = app
        .oneshot(
            Request::builder()
                .uri("/api/admin/protected")
                .header("Authorization", format!("Bearer {}", token))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn valid_token_reaches_handler_and_injects_identity() {
    let app = admin_router();
    let token = make_token(valid_claims());

    let response = app
        .oneshot(
            Request::builder()
                .uri("/api/admin/protected")
                .header("Authorization", format!("Bearer {}", token))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::OK);
}

#[tokio::test]
async fn health_endpoint_is_not_protected() {
    let app = Router::new()
        .route("/health", get(|| async { Json(json!({"status": "ok"})) }))
        .merge(admin_router());

    let response = app
        .oneshot(
            Request::builder()
                .uri("/health")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::OK);
}

#[tokio::test]
async fn ready_endpoint_is_not_protected() {
    let app = Router::new()
        .route("/ready", get(|| async { Json(json!({"status": "ready"})) }))
        .merge(admin_router());

    let response = app
        .oneshot(
            Request::builder()
                .uri("/ready")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::OK);
}

#[tokio::test]
async fn error_response_does_not_leak_details() {
    let app = admin_router();
    let response = app
        .oneshot(
            Request::builder()
                .uri("/api/admin/protected")
                .header("Authorization", "Bearer bad-token")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    let body = axum::body::to_bytes(response.into_body(), usize::MAX)
        .await
        .unwrap();
    let text = String::from_utf8_lossy(&body);
    assert!(text.contains("ADMIN_TOKEN_INVALID"));
    assert!(!text.contains("signature"));
    assert!(!text.contains("expired"));
}
