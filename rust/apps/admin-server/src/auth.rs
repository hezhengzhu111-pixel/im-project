use axum::{
    extract::{Request, State},
    http::{header, StatusCode},
    middleware::Next,
    response::{IntoResponse, Response},
    Json,
};
use jsonwebtoken::{decode, DecodingKey, Validation};
use serde::{Deserialize, Serialize};
use serde_json::json;

use crate::AppState;

#[derive(Clone)]
pub struct AdminAuthState {
    config: std::sync::Arc<crate::config::AppConfig>,
    redis: Option<redis::aio::ConnectionManager>,
}

impl AdminAuthState {
    pub fn from_app(state: &AppState) -> Self {
        Self {
            config: state.config.clone(),
            redis: Some(state.redis.clone()),
        }
    }

    #[cfg(test)]
    fn without_revocation_store(config: crate::config::AppConfig) -> Self {
        Self {
            config: std::sync::Arc::new(config),
            redis: None,
        }
    }
}

/// JWT claims expected for admin access tokens.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AdminClaims {
    pub admin_id: i64,
    pub username: String,
    pub roles: Vec<String>,
    pub exp: usize,
    pub iat: usize,
    pub jti: String,
}

/// Identity of an authenticated admin operator, attached to the request extensions.
///
/// Fields are read by admin handlers; `#[allow(dead_code)]` is used until those handlers
/// are wired up to extract `Extension<AdminIdentity>`.
#[derive(Debug, Clone)]
#[allow(dead_code)]
pub struct AdminIdentity {
    pub admin_id: i64,
    pub username: String,
    pub roles: Vec<String>,
    pub jti: String,
}

/// Middleware that requires a valid Bearer token for all admin routes.
///
/// On success, inserts [`AdminIdentity`] into request extensions.
/// On failure, returns a generic 401 with code `ADMIN_TOKEN_INVALID`;
/// no token-validation details are leaked to the client.
pub async fn require_admin_auth(
    State(state): State<AdminAuthState>,
    mut request: Request,
    next: Next,
) -> Result<Response, AdminAuthError> {
    let token = extract_bearer_token(&request)?;

    let decoding_key = DecodingKey::from_secret(state.config.jwt_secret.as_bytes());
    let mut validation = Validation::new(jsonwebtoken::Algorithm::HS256);
    validation.validate_exp = true;
    validation.set_required_spec_claims(&["exp"]);

    let claims = match decode::<AdminClaims>(&token, &decoding_key, &validation) {
        Ok(token_data) => token_data.claims,
        Err(error) => {
            tracing::debug!(error = %error, "admin token validation failed");
            return Err(AdminAuthError::unauthorized());
        }
    };

    let identity = AdminIdentity {
        admin_id: claims.admin_id,
        username: claims.username,
        roles: claims.roles,
        jti: claims.jti,
    };
    if !has_read_role(&identity.roles) {
        return Err(AdminAuthError::forbidden());
    }
    if is_write_method(request.method()) && !has_write_role(&identity.roles) {
        return Err(AdminAuthError::forbidden());
    }
    if let Some(mut redis) = state.redis.clone() {
        let revoked: bool = redis::cmd("EXISTS")
            .arg(format!("admin:auth:revoked:{}", identity.jti))
            .query_async(&mut redis)
            .await
            .map_err(|error| {
                tracing::warn!(error = %error, "admin token revocation check failed");
                AdminAuthError::unauthorized()
            })?;
        if revoked {
            return Err(AdminAuthError::unauthorized());
        }
    }
    request.extensions_mut().insert(identity);

    Ok(next.run(request).await)
}

fn has_read_role(roles: &[String]) -> bool {
    roles.iter().any(|role| {
        matches!(
            role.as_str(),
            "super" | "admin" | "admin-service" | "admin-read" | "admin-write"
        )
    })
}

fn has_write_role(roles: &[String]) -> bool {
    roles.iter().any(|role| {
        matches!(
            role.as_str(),
            "super" | "admin" | "admin-service" | "admin-write"
        )
    })
}

fn is_write_method(method: &axum::http::Method) -> bool {
    matches!(
        *method,
        axum::http::Method::POST
            | axum::http::Method::PUT
            | axum::http::Method::PATCH
            | axum::http::Method::DELETE
    )
}

fn extract_bearer_token(request: &Request) -> Result<String, AdminAuthError> {
    let auth_header = request
        .headers()
        .get(header::AUTHORIZATION)
        .and_then(|value| value.to_str().ok());

    match auth_header {
        Some(header) if header.starts_with("Bearer ") && header.len() > 7 => {
            Ok(header[7..].to_string())
        }
        _ => Err(AdminAuthError::unauthorized()),
    }
}

#[derive(Debug)]
pub struct AdminAuthError(StatusCode);

impl AdminAuthError {
    fn unauthorized() -> Self {
        Self(StatusCode::UNAUTHORIZED)
    }

    fn forbidden() -> Self {
        Self(StatusCode::FORBIDDEN)
    }
}

impl IntoResponse for AdminAuthError {
    fn into_response(self) -> Response {
        (
            self.0,
            Json(json!({
                "code": "ADMIN_TOKEN_INVALID",
                "message": "Unauthorized"
            })),
        )
            .into_response()
    }
}

#[cfg(test)]
mod tests;
