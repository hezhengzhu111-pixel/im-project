use axum::{
    extract::{Path, Query, State},
    Extension, Json,
};
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::Column;
use sqlx::Row;

use crate::error::AppError;
use crate::internal_client::{action_payload, post_admin_action};
use crate::AppState;

#[derive(Debug, Deserialize)]
pub struct UserListQuery {
    pub page_num: Option<i32>,
    pub page_size: Option<i32>,
    pub id: Option<i64>,
    pub username: Option<String>,
    pub nickname: Option<String>,
    pub phone: Option<String>,
    pub email: Option<String>,
    pub status: Option<i32>,
}

#[derive(Debug, Deserialize)]
pub struct ActionRequest {
    pub reason: String,
}

// GET /api/admin/users/list
pub async fn list_users(
    State(state): State<AppState>,
    Query(query): Query<UserListQuery>,
) -> Result<Json<Value>, AppError> {
    let page_num = query.page_num.unwrap_or(1).max(1);
    let page_size = query.page_size.unwrap_or(20).clamp(1, 100);
    let offset = i64::from((page_num - 1) * page_size);
    let page_size = i64::from(page_size);
    let filter = " FROM users WHERE (? IS NULL OR id = ?) \
        AND (? IS NULL OR LOCATE(?, username) > 0) \
        AND (? IS NULL OR LOCATE(?, nickname) > 0) \
        AND (? IS NULL OR phone = ?) \
        AND (? IS NULL OR LOWER(email) = LOWER(?)) \
        AND (? IS NULL OR status = ?)";
    let select_sql = format!(
        "SELECT id, username, nickname, avatar, phone, email, status, gender, signature, location, last_login_time, created_time{filter} ORDER BY created_time DESC LIMIT ? OFFSET ?"
    );
    let count_sql = format!("SELECT COUNT(*){filter}");
    let rows = sqlx::query(&select_sql)
        .bind(query.id)
        .bind(query.id)
        .bind(query.username.as_deref())
        .bind(query.username.as_deref())
        .bind(query.nickname.as_deref())
        .bind(query.nickname.as_deref())
        .bind(query.phone.as_deref())
        .bind(query.phone.as_deref())
        .bind(query.email.as_deref())
        .bind(query.email.as_deref())
        .bind(query.status)
        .bind(query.status)
        .bind(page_size)
        .bind(offset)
        .fetch_all(&state.user_db)
        .await?;
    let count: (i64,) = sqlx::query_as(&count_sql)
        .bind(query.id)
        .bind(query.id)
        .bind(query.username.as_deref())
        .bind(query.username.as_deref())
        .bind(query.nickname.as_deref())
        .bind(query.nickname.as_deref())
        .bind(query.phone.as_deref())
        .bind(query.phone.as_deref())
        .bind(query.email.as_deref())
        .bind(query.email.as_deref())
        .bind(query.status)
        .bind(query.status)
        .fetch_one(&state.user_db)
        .await?;

    let users: Vec<Value> = rows
        .iter()
        .map(|row| {
            let mut map = serde_json::Map::new();
            for (i, col) in row.columns().iter().enumerate() {
                let value: Value = match row.try_get::<String, _>(i) {
                    Ok(s) => Value::String(s),
                    Err(_) => match row.try_get::<i64, _>(i) {
                        Ok(n) => json!(n),
                        Err(_) => match row.try_get::<f64, _>(i) {
                            Ok(f) => json!(f),
                            Err(_) => match row.try_get::<bool, _>(i) {
                                Ok(b) => json!(b),
                                Err(_) => Value::Null,
                            },
                        },
                    },
                };
                map.insert(col.name().to_string(), value);
            }
            Value::Object(map)
        })
        .collect();

    Ok(Json(json!({
        "success": true,
        "message": "Success",
        "data": {
            "rows": users,
            "total": count.0
        }
    })))
}

// GET /api/admin/users/{id}
pub async fn get_user(
    State(state): State<AppState>,
    Path(user_id): Path<i64>,
) -> Result<Json<Value>, AppError> {
    let sql = "SELECT id, username, nickname, avatar, phone, email, status, gender, signature, location, last_login_time, created_time FROM users WHERE id = ?";
    let row = sqlx::query(sql)
        .bind(user_id)
        .fetch_one(&state.user_db)
        .await?;

    let mut map = serde_json::Map::new();
    for (i, col) in row.columns().iter().enumerate() {
        let value: Value = match row.try_get::<String, _>(i) {
            Ok(s) => Value::String(s),
            Err(_) => match row.try_get::<i64, _>(i) {
                Ok(n) => json!(n),
                Err(_) => match row.try_get::<f64, _>(i) {
                    Ok(f) => json!(f),
                    Err(_) => match row.try_get::<bool, _>(i) {
                        Ok(b) => json!(b),
                        Err(_) => Value::Null,
                    },
                },
            },
        };
        map.insert(col.name().to_string(), value);
    }

    Ok(Json(json!({
        "success": true,
        "message": "Success",
        "data": Value::Object(map)
    })))
}

// GET /api/admin/users/{id}/route
pub async fn get_user_route(
    State(state): State<AppState>,
    Path(user_id): Path<i64>,
) -> Result<Json<Value>, AppError> {
    let route: Option<String> = redis::cmd("HGET")
        .arg(&state.config.route_users_key)
        .arg(user_id)
        .query_async(&mut state.redis.clone())
        .await?;

    match route {
        Some(route_json) => {
            let route_value: Value = serde_json::from_str(&route_json).unwrap_or(Value::Null);
            Ok(Json(json!({
                "success": true,
                "message": "Success",
                "data": route_value
            })))
        }
        None => Ok(Json(json!({
            "success": true,
            "message": "User not online",
            "data": null
        }))),
    }
}

// POST /api/admin/users/{id}/disable
pub async fn disable_user(
    State(state): State<AppState>,
    Extension(identity): Extension<crate::auth::AdminIdentity>,
    Path(user_id): Path<i64>,
    Json(req): Json<ActionRequest>,
) -> Result<Json<Value>, AppError> {
    let path = format!("/api/admin/internal/users/{user_id}/disable");
    post_admin_action(&state, &path, action_payload(&identity, &req.reason)?).await?;
    Ok(Json(json!({
        "success": true,
        "message": "User disabled"
    })))
}

// POST /api/admin/users/{id}/enable
pub async fn enable_user(
    State(state): State<AppState>,
    Extension(identity): Extension<crate::auth::AdminIdentity>,
    Path(user_id): Path<i64>,
    Json(req): Json<ActionRequest>,
) -> Result<Json<Value>, AppError> {
    let path = format!("/api/admin/internal/users/{user_id}/enable");
    post_admin_action(&state, &path, action_payload(&identity, &req.reason)?).await?;
    Ok(Json(json!({
        "success": true,
        "message": "User enabled"
    })))
}

// POST /api/admin/users/{id}/force-offline
pub async fn force_offline(
    State(state): State<AppState>,
    Extension(identity): Extension<crate::auth::AdminIdentity>,
    Path(user_id): Path<i64>,
    Json(req): Json<ActionRequest>,
) -> Result<Json<Value>, AppError> {
    let path = format!("/api/admin/internal/users/{user_id}/force-offline");
    post_admin_action(&state, &path, action_payload(&identity, &req.reason)?).await?;
    Ok(Json(json!({
        "success": true,
        "message": "User forced offline"
    })))
}
