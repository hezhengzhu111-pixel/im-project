use super::{
    parse_bind_addr, parse_csv, AppConfig, DEFAULT_ALLOWED_ORIGINS, DEFAULT_BIND_ADDR,
    DEFAULT_JWT_SECRET,
};

#[test]
fn default_bind_addr_is_loopback() {
    let result = parse_bind_addr(None);
    assert_eq!(result, DEFAULT_BIND_ADDR);
}

#[test]
fn bind_addr_can_be_overridden() {
    let result = parse_bind_addr(Some("0.0.0.0"));
    assert_eq!(result, "0.0.0.0");
}

#[test]
fn whitespace_bind_addr_falls_back_to_default() {
    let result = parse_bind_addr(Some("   "));
    assert_eq!(result, DEFAULT_BIND_ADDR);
}

#[test]
fn default_allowed_origins_are_local() {
    let result = parse_csv(None, DEFAULT_ALLOWED_ORIGINS);
    assert_eq!(
        result,
        vec![
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:80",
            "http://localhost",
        ]
    );
}

#[test]
fn allowed_origins_can_be_overridden() {
    let result = parse_csv(
        Some("http://example.com:5173, http://app.local"),
        DEFAULT_ALLOWED_ORIGINS,
    );
    assert_eq!(result, vec!["http://example.com:5173", "http://app.local"]);
}

#[test]
fn empty_allowed_origins_falls_back_to_default() {
    let result = parse_csv(Some("   "), DEFAULT_ALLOWED_ORIGINS);
    assert_eq!(
        result,
        vec![
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:80",
            "http://localhost",
        ]
    );
}

#[test]
fn csv_parsing_trims_whitespace_and_skips_empty_parts() {
    let result = parse_csv(Some(", a , , b ,"), DEFAULT_ALLOWED_ORIGINS);
    assert_eq!(result, vec!["a", "b"]);
}

fn test_config_with_secret(secret: &str) -> AppConfig {
    AppConfig {
        env: "local".to_string(),
        port: 9090,
        bind_addr: DEFAULT_BIND_ADDR.to_string(),
        allowed_origins: vec![],
        user_db_url: String::new(),
        group_db_url: String::new(),
        file_db_url: String::new(),
        im_server_db_url: String::new(),
        db_max_connections: 1,
        redis_url: String::new(),
        jwt_secret: secret.to_string(),
        jwt_expiration_ms: 86_400_000,
        api_server_url: String::new(),
        im_server_url: String::new(),
        internal_secret: String::new(),
        route_users_key: String::new(),
        server_registry_key_prefix: String::new(),
    }
}

#[test]
fn local_env_allows_default_secret_with_warning() {
    let config = test_config_with_secret(DEFAULT_JWT_SECRET);
    let warnings = config.validate().expect("local validation should succeed");
    assert!(!warnings.is_empty());
    assert!(warnings[0].contains("default value"));
}

#[test]
fn local_env_allows_short_secret_with_warning() {
    let config = test_config_with_secret("short");
    let warnings = config.validate().expect("local validation should succeed");
    assert!(!warnings.is_empty());
    assert!(warnings[0].contains("shorter than"));
}

#[test]
fn prod_env_rejects_default_secret() {
    let mut config = test_config_with_secret(DEFAULT_JWT_SECRET);
    config.env = "prod".to_string();
    let result = config.validate();
    assert!(result.is_err());
    assert!(result.unwrap_err().to_string().contains("default value"));
}

#[test]
fn prod_env_rejects_short_secret() {
    let mut config = test_config_with_secret("short");
    config.env = "prod".to_string();
    let result = config.validate();
    assert!(result.is_err());
    assert!(result.unwrap_err().to_string().contains("shorter than"));
}

#[test]
fn prod_env_accepts_strong_secret() {
    let mut config = test_config_with_secret("a-very-strong-secret-that-is-at-least-32-bytes-long");
    config.env = "prod".to_string();
    let warnings = config.validate().expect("prod validation should succeed");
    assert!(warnings.is_empty());
}
