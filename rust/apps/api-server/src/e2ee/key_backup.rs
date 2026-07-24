use super::*;
use crate::auth::identity_from_headers;
use crate::error::AppError;
use crate::web::AppState;
use axum::extract::{Path, State};
use axum::http::HeaderMap;
use axum::Json;
use im_common::api::ApiResponse;
use sqlx::Row;

/// X25519 公钥的字节长度（Signal/X3DH 协议标准）。

/// Ed25519 签名的字节长度。
///
/// 当前协议约定使用 Ed25519 对 signed pre-key 进行签名，签名固定为 64 字节。
/// 如果未来支持其他签名算法（如 ECDSA P-256 的 64–72 字节可变长度），
/// 需要将此处替换为范围校验。

/// 上传加密备份。
///
/// POST /api/keys/backup
///
/// 业务目的：保存客户端加密后的密钥备份数据，用于跨设备恢复。
/// 认证要求：需要有效的 JWT access token。
/// 安全约束：服务端仅保存客户端加密后的密文（encryptedBackup），
/// 不保存明文私钥，解密密钥仅在客户端持有。
/// 返回语义：成功返回 "ok"，幂等更新。
pub(crate) async fn upload_backup(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(request): Json<UploadKeyBackupRequest>,
) -> Result<Json<ApiResponse<String>>, AppError> {
    let identity = identity_from_headers(&headers, &state.config)?;
    validate_backup_request(&request)?;
    ensure_device_belongs_to_user(&state.db, &request.device_id, identity.user_id).await?;

    sqlx::query(
        r#"INSERT INTO service_user_service_db.e2ee_key_backups
           (user_id, encrypted_backup_json, salt, source_device_id, backup_version, backup_format)
           VALUES (?, ?, ?, ?, ?, 'argon2id-aes256gcm-v1')
           ON DUPLICATE KEY UPDATE
             encrypted_backup_json = VALUES(encrypted_backup_json),
             salt = VALUES(salt),
             source_device_id = VALUES(source_device_id),
             backup_version = VALUES(backup_version),
             backup_format = VALUES(backup_format)"#,
    )
    .bind(identity.user_id)
    .bind(&request.encrypted_backup)
    .bind(&request.salt)
    .bind(&request.device_id)
    .bind(request.backup_version)
    .execute(&state.db)
    .await?;

    Ok(Json(ApiResponse::success("ok".to_string())))
}

/// 获取当前用户的加密备份。
///
/// GET /api/keys/backup
///
/// 业务目的：拉取之前上传的加密密钥备份，用于跨设备恢复密钥。
/// 认证要求：需要有效的 JWT access token。
/// 安全约束：返回的是客户端加密后的密文，服务端不持有解密能力。
/// 返回语义：返回 encryptedBackup 和 salt，不存在返回 404。
pub(crate) async fn get_backup(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Json<ApiResponse<KeyBackupDto>>, AppError> {
    let identity = identity_from_headers(&headers, &state.config)?;

    let row = sqlx::query(
        r#"SELECT encrypted_backup_json, salt, source_device_id, backup_version,
                  backup_format, updated_time
           FROM service_user_service_db.e2ee_key_backups
           WHERE user_id = ? AND encrypted_backup_json <> '' AND backup_version = 1"#,
    )
    .bind(identity.user_id)
    .fetch_optional(&state.db)
    .await?;

    match row {
        Some(row) => {
            let source_device_id: Option<String> = row.get("source_device_id");
            let Some(source_device_id) = source_device_id else {
                return Err(AppError::NotFound("backup not found".to_string()));
            };
            let updated_time: chrono::NaiveDateTime = row.get("updated_time");
            Ok(Json(ApiResponse::success(KeyBackupDto {
                source_device_id,
                encrypted_backup: row.get("encrypted_backup_json"),
                salt: row.get("salt"),
                backup_version: row.get("backup_version"),
                backup_format: row.get("backup_format"),
                updated_at: format_datetime(updated_time),
            })))
        }
        None => Err(AppError::NotFound("backup not found".to_string())),
    }
}

/// 删除当前用户的指定设备。
///
/// DELETE /api/keys/device/:id
///
/// 业务目的：软删除指定设备及其关联的一次性预密钥，使其不再被其他用户发现。
/// 认证要求：需要有效的 JWT access token。
/// 安全约束：只能删除自己的设备（user_id 匹配），事务内操作。
/// 返回语义：成功返回 "ok"；重复撤销同一自有设备仍返回成功，设备不存在返回 404。
pub(crate) async fn delete_device(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(device_id): Path<String>,
) -> Result<Json<ApiResponse<String>>, AppError> {
    let identity = identity_from_headers(&headers, &state.config)?;

    if device_id.is_empty() || device_id.len() > MAX_DEVICE_ID_LEN {
        return Err(AppError::BadRequest("invalid device_id".to_string()));
    }

    let mut tx = state.db.begin().await?;

    // 锁定自有设备记录。保留已删除记录使重试具备幂等语义，同时绝不
    // 暴露或修改其他用户的同名 device_id。
    let owned_device = sqlx::query(
        "SELECT status FROM service_user_service_db.e2ee_devices \
         WHERE user_id = ? AND device_id = ? FOR UPDATE",
    )
    .bind(identity.user_id)
    .bind(&device_id)
    .fetch_optional(&mut *tx)
    .await?;

    if owned_device.is_none() {
        tx.rollback().await.ok();
        return Err(AppError::NotFound("device not found".to_string()));
    }

    // 软删除设备记录（只能删自己的）。重复执行保持成功。
    sqlx::query(
        "UPDATE service_user_service_db.e2ee_devices \
         SET status = 'deleted', revoked_at = COALESCE(revoked_at, NOW()) \
         WHERE user_id = ? AND device_id = ?",
    )
    .bind(identity.user_id)
    .bind(&device_id)
    .execute(&mut *tx)
    .await?;

    // 级联删除该设备的一次性预密钥
    sqlx::query(
        "DELETE FROM service_user_service_db.e2ee_one_time_pre_keys \
         WHERE user_id = ? AND device_id = ?",
    )
    .bind(identity.user_id)
    .bind(&device_id)
    .execute(&mut *tx)
    .await?;

    sqlx::query(
        "DELETE FROM service_user_service_db.e2ee_pre_key_claims \
         WHERE (requester_user_id = ? AND requester_device_id = ?) \
            OR (target_user_id = ? AND target_device_id = ?)",
    )
    .bind(identity.user_id)
    .bind(&device_id)
    .bind(identity.user_id)
    .bind(&device_id)
    .execute(&mut *tx)
    .await?;

    sqlx::query(
        "UPDATE service_user_service_db.e2ee_conversation_sessions \
         SET needs_rotation = 1, rotate_reason = 'device_revoked' \
         WHERE sender_device_id = ? \
            OR JSON_CONTAINS(recipient_device_ids_json, JSON_QUOTE(?), '$')",
    )
    .bind(&device_id)
    .bind(&device_id)
    .execute(&mut *tx)
    .await?;

    sqlx::query(
        "DELETE FROM service_user_service_db.e2ee_conversation_session_members \
         WHERE user_id = ? AND device_id = ?",
    )
    .bind(identity.user_id)
    .bind(&device_id)
    .execute(&mut *tx)
    .await?;

    sqlx::query(
        "DELETE FROM service_user_service_db.e2ee_sender_keys \
         WHERE recipient_id = ? AND device_id = ?",
    )
    .bind(identity.user_id)
    .bind(&device_id)
    .execute(&mut *tx)
    .await?;

    sqlx::query(
        "DELETE delivery FROM service_message_service_db.message_deliveries delivery \
         JOIN service_message_service_db.messages message ON message.id = delivery.message_id \
         WHERE delivery.device_id = ? AND (message.sender_id = ? OR message.receiver_id = ?)",
    )
    .bind(&device_id)
    .bind(identity.user_id)
    .bind(identity.user_id)
    .execute(&mut *tx)
    .await?;

    tx.commit().await?;

    Ok(Json(ApiResponse::success("ok".to_string())))
}
