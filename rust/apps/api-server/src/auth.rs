use crate::config::AppConfig;
use crate::error::AppError;
use crate::web::AppState;
use axum::body::Body;
use axum::extract::{Request, State};
use axum::http::{header, HeaderMap};
use axum::middleware::Next;
use axum::response::{IntoResponse, Response};
use im_common::auth::{parse_bearer, validate_access_token, Identity};

pub fn identity_from_headers(
    headers: &HeaderMap,
    config: &AppConfig,
) -> Result<Identity, AppError> {
    let token = access_token_from_headers(headers, config);
    let Some(token) = token else {
        return Err(AppError::Unauthorized("TOKEN_EMPTY".to_string()));
    };
    validate_access_token(&token, &config.jwt_secret)
        .map_err(|_| AppError::Unauthorized("TOKEN_INVALID".to_string()))
}

pub(crate) fn access_token_from_headers(headers: &HeaderMap, config: &AppConfig) -> Option<String> {
    headers
        .get(header::AUTHORIZATION)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| parse_bearer(Some(value)))
        .or_else(|| cookie_value(headers, &config.access_cookie_name))
}

pub(crate) async fn active_identity_from_headers(
    state: &AppState,
    headers: &HeaderMap,
) -> Result<Identity, AppError> {
    let token = access_token_from_headers(headers, &state.config)
        .ok_or_else(|| AppError::Unauthorized("TOKEN_EMPTY".to_string()))?;
    let parsed = crate::auth_api::validate_access_token_result(state, &token, true).await?;
    let user_id = parsed
        .user_id
        .ok_or_else(|| AppError::Unauthorized("TOKEN_INVALID".to_string()))?;
    let username = parsed
        .username
        .ok_or_else(|| AppError::Unauthorized("TOKEN_INVALID".to_string()))?;
    let status: Option<i8> =
        sqlx::query_scalar("SELECT status FROM service_user_service_db.users WHERE id = ? LIMIT 1")
            .bind(user_id)
            .fetch_optional(&state.db)
            .await?;
    if status != Some(1) {
        return Err(AppError::Unauthorized("USER_DISABLED".to_string()));
    }
    Ok(Identity { user_id, username })
}

pub(crate) async fn require_active_access_token(
    State(state): State<AppState>,
    mut request: Request<Body>,
    next: Next,
) -> Response {
    if is_api_auth_whitelist(request.uri().path()) {
        return next.run(request).await;
    }
    match active_identity_from_headers(&state, request.headers()).await {
        Ok(identity) => {
            request.extensions_mut().insert(identity);
            next.run(request).await
        }
        Err(error) => error.into_response(),
    }
}

pub fn is_api_auth_whitelist(path: &str) -> bool {
    matches!(
        path,
        "/api/user/login"
            | "/api/user/register"
            | "/api/user/check-username"
            | "/api/auth/refresh"
            | "/api/auth/parse"
            | "/api/message/config"
    ) || path.starts_with("/api/auth/internal/")
        || path.starts_with("/api/admin/internal/")
        || path.starts_with("/api/ai/internal/")
        || path.starts_with("/api/group/internal/")
}

pub fn is_gateway_whitelist(path: &str) -> bool {
    [
        "/actuator",
        "/health",
        "/ready",
        "/v3/api-docs",
        "/swagger-ui",
        "/swagger-ui.html",
        "/api/user/login",
        "/api/user/register",
        "/api/user/check-username",
        "/api/auth/refresh",
        "/api/auth/parse",
    ]
    .iter()
    .any(|prefix| path == *prefix || path.starts_with(&format!("{prefix}/")))
}

fn cookie_value(headers: &HeaderMap, name: &str) -> Option<String> {
    let raw = headers.get(header::COOKIE)?.to_str().ok()?;
    raw.split(';').find_map(|part| {
        let (key, value) = part.trim().split_once('=')?;
        (key.trim() == name)
            .then(|| value.trim().to_string())
            .filter(|value| !value.is_empty())
    })
}

#[cfg(test)]
mod auth_whitelist_tests {
    use super::{is_api_auth_whitelist, is_gateway_whitelist};

    // ── 正确命中白名单 ──────────────────────────────────

    #[test]
    fn exact_match_login() {
        assert!(is_gateway_whitelist("/api/user/login"));
    }

    #[test]
    fn exact_match_register() {
        assert!(is_gateway_whitelist("/api/user/register"));
    }

    #[test]
    fn exact_match_check_username() {
        assert!(is_gateway_whitelist("/api/user/check-username"));
    }

    #[test]
    fn exact_match_auth_parse() {
        assert!(is_gateway_whitelist("/api/auth/parse"));
    }

    #[test]
    fn exact_match_auth_refresh() {
        assert!(is_gateway_whitelist("/api/auth/refresh"));
    }

    #[test]
    fn exact_match_health() {
        assert!(is_gateway_whitelist("/health"));
    }

    #[test]
    fn exact_match_ready() {
        assert!(is_gateway_whitelist("/ready"));
    }

    #[test]
    fn subpath_of_login() {
        // /api/user/login/extra 应该命中，因为它是 /api/user/login/ 的子路径
        assert!(is_gateway_whitelist("/api/user/login/extra"));
    }

    #[test]
    fn subpath_of_swagger_ui() {
        assert!(is_gateway_whitelist("/swagger-ui/index.html"));
    }

    #[test]
    fn subpath_of_actuator() {
        assert!(is_gateway_whitelist("/actuator/health"));
    }

    #[test]
    fn subpath_of_api_docs() {
        assert!(is_gateway_whitelist("/v3/api-docs/swagger-config"));
    }

    // ── 不应命中白名单（路径边界防护）─────────────────────

    #[test]
    fn reject_login_xyz() {
        assert!(!is_gateway_whitelist("/api/user/loginXYZ"));
    }

    #[test]
    fn reject_parse_anything() {
        assert!(!is_gateway_whitelist("/api/auth/parseAnything"));
    }

    #[test]
    fn reject_refresh_token() {
        assert!(!is_gateway_whitelist("/api/auth/refreshToken"));
    }

    #[test]
    fn reject_register_extra() {
        assert!(!is_gateway_whitelist("/api/user/registerExtra"));
    }

    #[test]
    fn reject_healthcheck() {
        assert!(!is_gateway_whitelist("/healthcheck"));
    }

    #[test]
    fn reject_readystate() {
        assert!(!is_gateway_whitelist("/readystate"));
    }

    #[test]
    fn reject_actuatorx() {
        assert!(!is_gateway_whitelist("/actuatorX"));
    }

    #[test]
    fn reject_swagger_uix() {
        assert!(!is_gateway_whitelist("/swagger-uiX"));
    }

    #[test]
    fn reject_completely_unrelated() {
        assert!(!is_gateway_whitelist("/api/admin/dashboard"));
    }

    #[test]
    fn reject_empty_path() {
        assert!(!is_gateway_whitelist(""));
    }

    #[test]
    fn api_whitelist_allows_only_public_and_signed_internal_routes() {
        assert!(is_api_auth_whitelist("/api/user/login"));
        assert!(is_api_auth_whitelist("/api/message/config"));
        assert!(is_api_auth_whitelist("/api/auth/internal/validate-token"));
        assert!(!is_api_auth_whitelist("/api/user/search"));
        assert!(!is_api_auth_whitelist("/api/user/logout"));
        assert!(!is_api_auth_whitelist("/api/ai/summary"));
    }
}
