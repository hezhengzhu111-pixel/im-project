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
pub struct FileListQuery {
    pub page_num: Option<i32>,
    pub page_size: Option<i32>,
    pub id: Option<i64>,
    pub user_id: Option<i64>,
    pub file_type: Option<String>,
    pub filename: Option<String>,
}

#[derive(Debug, Deserialize)]
pub struct ActionRequest {
    pub reason: String,
}

// GET /api/admin/files/list
pub async fn list_files(
    State(state): State<AppState>,
    Query(query): Query<FileListQuery>,
) -> Result<Json<Value>, AppError> {
    let page_num = query.page_num.unwrap_or(1).max(1);
    let page_size = query.page_size.unwrap_or(20).clamp(1, 100);
    let offset = i64::from((page_num - 1) * page_size);
    let page_size = i64::from(page_size);
    let filter = " FROM file_metadata WHERE (? IS NULL OR id = ?) \
        AND (? IS NULL OR user_id = ?) \
        AND (? IS NULL OR file_type = ?) \
        AND (? IS NULL OR LOCATE(?, filename) > 0)";
    let select_sql = format!(
        "SELECT id, filename, file_type, size, user_id, url, path, status, created_time{filter} ORDER BY created_time DESC LIMIT ? OFFSET ?"
    );
    let count_sql = format!("SELECT COUNT(*){filter}");
    let rows = sqlx::query(&select_sql)
        .bind(query.id)
        .bind(query.id)
        .bind(query.user_id)
        .bind(query.user_id)
        .bind(query.file_type.as_deref())
        .bind(query.file_type.as_deref())
        .bind(query.filename.as_deref())
        .bind(query.filename.as_deref())
        .bind(page_size)
        .bind(offset)
        .fetch_all(&state.file_db)
        .await?;
    let count: (i64,) = sqlx::query_as(&count_sql)
        .bind(query.id)
        .bind(query.id)
        .bind(query.user_id)
        .bind(query.user_id)
        .bind(query.file_type.as_deref())
        .bind(query.file_type.as_deref())
        .bind(query.filename.as_deref())
        .bind(query.filename.as_deref())
        .fetch_one(&state.file_db)
        .await?;

    let files: Vec<Value> = rows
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
            "rows": files,
            "total": count.0
        }
    })))
}

// GET /api/admin/files/{id}
pub async fn get_file(
    State(state): State<AppState>,
    Path(file_id): Path<i64>,
) -> Result<Json<Value>, AppError> {
    let sql = "SELECT id, filename, file_type, size, user_id, url, path, status, created_time FROM file_metadata WHERE id = ?";
    let row = sqlx::query(sql)
        .bind(file_id)
        .fetch_one(&state.file_db)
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

// GET /api/admin/files/stats
pub async fn get_storage_stats(State(state): State<AppState>) -> Result<Json<Value>, AppError> {
    let sql = "SELECT 
        COUNT(*) as total_files,
        COALESCE(SUM(size), 0) as total_size,
        SUM(CASE WHEN file_type = 'image' THEN 1 ELSE 0 END) as image_count,
        COALESCE(SUM(CASE WHEN file_type = 'image' THEN size ELSE 0 END), 0) as image_size,
        SUM(CASE WHEN file_type = 'video' THEN 1 ELSE 0 END) as video_count,
        COALESCE(SUM(CASE WHEN file_type = 'video' THEN size ELSE 0 END), 0) as video_size,
        SUM(CASE WHEN file_type = 'audio' THEN 1 ELSE 0 END) as audio_count,
        COALESCE(SUM(CASE WHEN file_type = 'audio' THEN size ELSE 0 END), 0) as audio_size,
        SUM(CASE WHEN file_type = 'file' THEN 1 ELSE 0 END) as file_count,
        COALESCE(SUM(CASE WHEN file_type = 'file' THEN size ELSE 0 END), 0) as file_size
        FROM file_metadata WHERE status = 1";

    let row = sqlx::query(sql).fetch_one(&state.file_db).await?;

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

// POST /api/admin/files/{id}/delete
pub async fn delete_file(
    State(state): State<AppState>,
    Extension(identity): Extension<crate::auth::AdminIdentity>,
    Path(file_id): Path<i64>,
    Json(req): Json<ActionRequest>,
) -> Result<Json<Value>, AppError> {
    let path = format!("/api/admin/internal/files/{file_id}/delete");
    post_admin_action(&state, &path, action_payload(&identity, &req.reason)?).await?;
    Ok(Json(json!({
        "success": true,
        "message": "File deleted"
    })))
}
