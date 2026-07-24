use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use hmac::{Hmac, Mac};
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::error::AppError;
use crate::AppState;

type HmacSha256 = Hmac<Sha256>;

pub async fn post_admin_action(
    state: &AppState,
    path: &str,
    payload: Value,
) -> Result<(), AppError> {
    let body = serde_json::to_vec(&payload)?;
    let timestamp = chrono::Utc::now().timestamp_millis().to_string();
    let nonce = uuid::Uuid::new_v4().to_string();
    let body_hash = URL_SAFE_NO_PAD.encode(Sha256::digest(&body));
    let canonical = format!(
        "method=POST&path={}&bodyHash={}&ts={}&nonce={}",
        normalize_path(path),
        body_hash,
        timestamp,
        nonce
    );
    let mut mac = HmacSha256::new_from_slice(state.config.internal_secret.as_bytes())
        .map_err(|_| AppError::Upstream("invalid internal signing key".to_string()))?;
    mac.update(canonical.as_bytes());
    let signature = URL_SAFE_NO_PAD.encode(mac.finalize().into_bytes());
    let url = format!(
        "{}{}",
        state.config.api_server_url.trim_end_matches('/'),
        normalize_path(path)
    );
    let response = state
        .http
        .post(url)
        .header("X-Internal-Timestamp", timestamp)
        .header("X-Internal-Nonce", nonce)
        .header("X-Internal-Signature", signature)
        .header(reqwest::header::CONTENT_TYPE, "application/json")
        .body(body)
        .send()
        .await?;
    if !response.status().is_success() {
        tracing::warn!(status = %response.status(), path, "admin action rejected by api-server");
        return Err(AppError::Upstream(format!(
            "api-server rejected admin action with status {}",
            response.status()
        )));
    }
    Ok(())
}

pub fn action_payload(
    identity: &crate::auth::AdminIdentity,
    reason: &str,
) -> Result<Value, AppError> {
    let reason = reason.trim();
    if !(3..=500).contains(&reason.chars().count()) {
        return Err(AppError::BadRequest(
            "reason must contain between 3 and 500 characters".to_string(),
        ));
    }
    Ok(serde_json::json!({
        "requestId": uuid::Uuid::new_v4().to_string(),
        "operatorId": identity.admin_id,
        "operatorUsername": identity.username,
        "reason": reason
    }))
}

fn normalize_path(path: &str) -> String {
    let path = path.split('?').next().unwrap_or("/");
    if path.starts_with('/') {
        path.to_string()
    } else {
        format!("/{path}")
    }
}
