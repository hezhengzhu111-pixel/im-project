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
pub struct GroupListQuery {
    pub page_num: Option<i32>,
    pub page_size: Option<i32>,
    pub id: Option<i64>,
    pub name: Option<String>,
    pub owner_id: Option<i64>,
    pub status: Option<i32>,
}

#[derive(Debug, Deserialize)]
pub struct ActionRequest {
    pub reason: String,
}

// GET /api/admin/groups/list
pub async fn list_groups(
    State(state): State<AppState>,
    Query(query): Query<GroupListQuery>,
) -> Result<Json<Value>, AppError> {
    let page_num = query.page_num.unwrap_or(1).max(1);
    let page_size = query.page_size.unwrap_or(20).clamp(1, 100);
    let offset = i64::from((page_num - 1) * page_size);
    let page_size = i64::from(page_size);
    let filter = " WHERE (? IS NULL OR g.id = ?) \
        AND (? IS NULL OR LOCATE(?, g.name) > 0) \
        AND (? IS NULL OR g.owner_id = ?) \
        AND (? IS NULL OR g.status = ?)";
    let select_sql = format!(
        "SELECT g.id, g.name, g.avatar, g.owner_id, g.announcement, g.announcement AS description, \
         g.member_count, g.max_members, g.status, g.created_time, \
         u.username AS owner_username, u.nickname AS owner_nickname \
         FROM im_group g LEFT JOIN service_user_service_db.users u ON g.owner_id = u.id \
         {filter} ORDER BY g.created_time DESC LIMIT ? OFFSET ?"
    );
    let count_sql = format!("SELECT COUNT(*) FROM im_group g{filter}");
    let rows = sqlx::query(&select_sql)
        .bind(query.id)
        .bind(query.id)
        .bind(query.name.as_deref())
        .bind(query.name.as_deref())
        .bind(query.owner_id)
        .bind(query.owner_id)
        .bind(query.status)
        .bind(query.status)
        .bind(page_size)
        .bind(offset)
        .fetch_all(&state.group_db)
        .await?;
    let count: (i64,) = sqlx::query_as(&count_sql)
        .bind(query.id)
        .bind(query.id)
        .bind(query.name.as_deref())
        .bind(query.name.as_deref())
        .bind(query.owner_id)
        .bind(query.owner_id)
        .bind(query.status)
        .bind(query.status)
        .fetch_one(&state.group_db)
        .await?;

    let groups: Vec<Value> = rows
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
            "rows": groups,
            "total": count.0
        }
    })))
}

// GET /api/admin/groups/{id}
pub async fn get_group(
    State(state): State<AppState>,
    Path(group_id): Path<i64>,
) -> Result<Json<Value>, AppError> {
    let sql =
        "SELECT g.id, g.name, g.avatar, g.owner_id, g.announcement, g.announcement AS description,
               g.member_count, g.max_members, g.status, g.created_time,
               u.username as owner_username, u.nickname as owner_nickname
               FROM im_group g
               LEFT JOIN service_user_service_db.users u ON g.owner_id = u.id
               WHERE g.id = ?";
    let row = sqlx::query(sql)
        .bind(group_id)
        .fetch_one(&state.group_db)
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

// GET /api/admin/groups/{id}/members
pub async fn get_group_members(
    State(state): State<AppState>,
    Path(group_id): Path<i64>,
) -> Result<Json<Value>, AppError> {
    let sql =
        "SELECT gm.user_id as member_id, u.username, u.nickname, gm.role, gm.status, gm.join_time
               FROM im_group_member gm
               LEFT JOIN service_user_service_db.users u ON gm.user_id = u.id
               WHERE gm.group_id = ?";
    let rows = sqlx::query(sql)
        .bind(group_id)
        .fetch_all(&state.group_db)
        .await?;

    let members: Vec<Value> = rows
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
        "data": members
    })))
}

// POST /api/admin/groups/{id}/dismiss
pub async fn dismiss_group(
    State(state): State<AppState>,
    Extension(identity): Extension<crate::auth::AdminIdentity>,
    Path(group_id): Path<i64>,
    Json(req): Json<ActionRequest>,
) -> Result<Json<Value>, AppError> {
    let path = format!("/api/admin/internal/groups/{group_id}/dismiss");
    post_admin_action(&state, &path, action_payload(&identity, &req.reason)?).await?;
    Ok(Json(json!({
        "success": true,
        "message": "Group dismissed"
    })))
}
