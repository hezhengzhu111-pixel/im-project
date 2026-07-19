use axum::body::Bytes;
use axum::extract::{OriginalUri, Path, State};
use axum::http::HeaderMap;
use axum::routing::post;
use axum::{Json, Router};
use im_common::api::ApiResponse;
use redis::AsyncCommands;
use serde::Deserialize;

use crate::auth_api::{internal_signature_headers, revoke_user_tokens, validate_internal_request};
use crate::error::AppError;
use crate::web::AppState;

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct AdminActionRequest {
    request_id: String,
    operator_id: i64,
    operator_username: String,
    reason: String,
}

pub fn routes() -> Router<AppState> {
    Router::new()
        .route("/api/admin/internal/users/{id}/disable", post(disable_user))
        .route("/api/admin/internal/users/{id}/enable", post(enable_user))
        .route(
            "/api/admin/internal/users/{id}/force-offline",
            post(force_offline),
        )
        .route(
            "/api/admin/internal/groups/{id}/dismiss",
            post(dismiss_group),
        )
        .route("/api/admin/internal/files/{id}/delete", post(delete_file))
}

async fn disable_user(
    State(state): State<AppState>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
    Path(user_id): Path<i64>,
    body: Bytes,
) -> Result<Json<ApiResponse<bool>>, AppError> {
    let request = authenticate_action(&state, &headers, uri.path(), &body).await?;
    ensure_user_exists(&state, user_id).await?;
    sqlx::query("UPDATE service_user_service_db.users SET status = 0 WHERE id = ?")
        .bind(user_id)
        .execute(&state.db)
        .await?;
    revoke_user_tokens(&state, user_id).await?;
    disconnect_user(&state, user_id).await?;
    audit_action(&state, &request, "USER_DISABLE", "user", user_id).await?;
    Ok(Json(ApiResponse::success(true)))
}

async fn enable_user(
    State(state): State<AppState>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
    Path(user_id): Path<i64>,
    body: Bytes,
) -> Result<Json<ApiResponse<bool>>, AppError> {
    let request = authenticate_action(&state, &headers, uri.path(), &body).await?;
    ensure_user_exists(&state, user_id).await?;
    sqlx::query("UPDATE service_user_service_db.users SET status = 1 WHERE id = ?")
        .bind(user_id)
        .execute(&state.db)
        .await?;
    audit_action(&state, &request, "USER_ENABLE", "user", user_id).await?;
    Ok(Json(ApiResponse::success(true)))
}

async fn force_offline(
    State(state): State<AppState>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
    Path(user_id): Path<i64>,
    body: Bytes,
) -> Result<Json<ApiResponse<bool>>, AppError> {
    let request = authenticate_action(&state, &headers, uri.path(), &body).await?;
    ensure_user_exists(&state, user_id).await?;
    revoke_user_tokens(&state, user_id).await?;
    disconnect_user(&state, user_id).await?;
    audit_action(&state, &request, "USER_FORCE_OFFLINE", "user", user_id).await?;
    Ok(Json(ApiResponse::success(true)))
}

async fn dismiss_group(
    State(state): State<AppState>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
    Path(group_id): Path<i64>,
    body: Bytes,
) -> Result<Json<ApiResponse<bool>>, AppError> {
    let request = authenticate_action(&state, &headers, uri.path(), &body).await?;
    let exists: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM service_group_service_db.im_group WHERE id = ?)",
    )
    .bind(group_id)
    .fetch_one(&state.db)
    .await?;
    if !exists {
        return Err(AppError::NotFound("group not found".to_string()));
    }
    let mut tx = state.db.begin().await?;
    sqlx::query("UPDATE service_group_service_db.im_group SET status = 0 WHERE id = ?")
        .bind(group_id)
        .execute(&mut *tx)
        .await?;
    sqlx::query("DELETE FROM service_user_service_db.e2ee_sender_keys WHERE group_id = ?")
        .bind(group_id)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    let mut redis = state.redis_manager.clone();
    let cache_delete: redis::RedisResult<i64> = redis::cmd("DEL")
        .arg(format!("group:active:{group_id}"))
        .arg(format!("group:members:{group_id}"))
        .query_async(&mut redis)
        .await;
    if let Err(error) = cache_delete {
        tracing::warn!(group_id, error = %error, "failed to clear dismissed group cache");
    }
    audit_action(&state, &request, "GROUP_DISMISS", "group", group_id).await?;
    Ok(Json(ApiResponse::success(true)))
}

async fn delete_file(
    State(state): State<AppState>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
    Path(file_id): Path<i64>,
    body: Bytes,
) -> Result<Json<ApiResponse<bool>>, AppError> {
    let request = authenticate_action(&state, &headers, uri.path(), &body).await?;
    let stored_path: Option<String> = sqlx::query_scalar(
        "SELECT path FROM service_file_service_db.file_metadata WHERE id = ? AND status = 1",
    )
    .bind(file_id)
    .fetch_optional(&state.db)
    .await?;
    let stored_path =
        stored_path.ok_or_else(|| AppError::NotFound("file not found".to_string()))?;
    let relative = safe_relative_path(&stored_path)?;
    let path = state.config.storage_base_dir.join(relative);
    match tokio::fs::remove_file(path).await {
        Ok(()) => {}
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        Err(error) => return Err(AppError::Io(error)),
    }
    sqlx::query("UPDATE service_file_service_db.file_metadata SET status = 0 WHERE id = ?")
        .bind(file_id)
        .execute(&state.db)
        .await?;
    audit_action(&state, &request, "FILE_DELETE", "file", file_id).await?;
    Ok(Json(ApiResponse::success(true)))
}

async fn authenticate_action(
    state: &AppState,
    headers: &HeaderMap,
    path: &str,
    body: &[u8],
) -> Result<AdminActionRequest, AppError> {
    validate_internal_request(state, headers, "POST", path, body).await?;
    let request: AdminActionRequest = serde_json::from_slice(body)?;
    if request.request_id.len() > 64
        || uuid::Uuid::parse_str(request.request_id.trim()).is_err()
        || request.operator_id <= 0
        || request.operator_username.trim().is_empty()
        || request.operator_username.len() > 128
        || !(3..=500).contains(&request.reason.trim().chars().count())
    {
        return Err(AppError::BadRequest(
            "invalid admin action context".to_string(),
        ));
    }
    Ok(request)
}

async fn ensure_user_exists(state: &AppState, user_id: i64) -> Result<(), AppError> {
    let exists: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM service_user_service_db.users WHERE id = ?)",
    )
    .bind(user_id)
    .fetch_one(&state.db)
    .await?;
    if !exists {
        return Err(AppError::NotFound("user not found".to_string()));
    }
    Ok(())
}

async fn disconnect_user(state: &AppState, user_id: i64) -> Result<(), AppError> {
    let mut redis = state.route_redis_manager.clone();
    let nodes = crate::route::server_nodes(&mut redis, &state.config).await?;
    let path = format!("/api/im/offline/{user_id}");
    for node in nodes {
        let headers = internal_signature_headers("POST", &path, &[], &state.config)?;
        let url = format!("{}{}", node.internal_http_url.trim_end_matches('/'), path);
        let response = state
            .http
            .post(url)
            .headers(headers)
            .body(Vec::new())
            .send()
            .await?;
        if !response.status().is_success() {
            return Err(AppError::Upstream(format!(
                "im-server rejected disconnect with status {}",
                response.status()
            )));
        }
    }
    let _: i64 = redis.hdel(&state.config.route_users_key, user_id).await?;
    Ok(())
}

async fn audit_action(
    state: &AppState,
    request: &AdminActionRequest,
    action: &str,
    target_type: &str,
    target_id: i64,
) -> Result<(), AppError> {
    sqlx::query(
        "INSERT INTO service_user_service_db.admin_operation_audit \
         (request_id, operator_id, operator_username, action, target_type, target_id, reason, status) \
         VALUES (?, ?, ?, ?, ?, ?, ?, 'SUCCESS')",
    )
    .bind(request.request_id.trim())
    .bind(request.operator_id)
    .bind(request.operator_username.trim())
    .bind(action)
    .bind(target_type)
    .bind(target_id)
    .bind(request.reason.trim())
    .execute(&state.db)
    .await?;
    Ok(())
}

fn safe_relative_path(path: &str) -> Result<std::path::PathBuf, AppError> {
    let normalized = path.replace('\\', "/");
    let mut safe = std::path::PathBuf::new();
    for segment in normalized.split('/') {
        if segment.is_empty() || segment == "." || segment == ".." {
            return Err(AppError::BadRequest("invalid stored file path".to_string()));
        }
        safe.push(segment);
    }
    Ok(safe)
}
