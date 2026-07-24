use crate::auth_api;
use crate::background_task;
use crate::config::{AppConfig, EventStreamConfig};
use crate::local_cache;
use crate::observability;
use crate::redis_streams;
use crate::route::{parse_user_routes, UserRoute};
use futures_util::stream::{FuturesUnordered, StreamExt};
use im_common::event::{ImEvent, ImEventType};
use im_common::time;
use redis::Commands;
use reqwest::Client;
use serde::Serialize;
use serde_json::Value;
use sqlx::MySqlPool;
use std::collections::{BTreeSet, HashMap};
use std::sync::Arc;
use std::thread;
use std::time::Duration;

const GROUP_MEMBERS_CACHE_TTL_SECONDS: u64 = 5 * 60;
const INTERNAL_PUSH_BATCH_SIZE: usize = 500;

pub fn spawn(config: Arc<AppConfig>, db: MySqlPool) {
    if !config.push_dispatcher_enabled {
        tracing::info!("api-server push dispatcher disabled");
        return;
    }
    for stream in config.event_streams() {
        let task_config = config.clone();
        let task_db = db.clone();
        let handle = tokio::runtime::Handle::current();
        let task_name = match stream.kind {
            crate::config::EventStreamKind::Private => "push-dispatcher-private",
            crate::config::EventStreamKind::Group => "push-dispatcher-group",
        };
        background_task::spawn(task_name, move || run(task_config, stream, task_db, handle));
    }
}

fn run(
    config: Arc<AppConfig>,
    stream: EventStreamConfig,
    db: MySqlPool,
    handle: tokio::runtime::Handle,
) {
    let group_id = stream_group_id(&config.push_dispatcher_group_id, &stream);
    tracing::info!(
        kind = stream.kind.as_str(),
        stream = %stream.stream_key,
        group = %group_id,
        "api-server embedded push dispatcher started"
    );
    loop {
        match connect_and_consume(config.clone(), stream.clone(), db.clone(), handle.clone()) {
            Ok(()) => {}
            Err(error) => {
                tracing::warn!(error = %error, "embedded push dispatcher failed");
                thread::sleep(Duration::from_secs(2));
            }
        }
    }
}

fn connect_and_consume(
    config: Arc<AppConfig>,
    stream: EventStreamConfig,
    db: MySqlPool,
    handle: tokio::runtime::Handle,
) -> anyhow::Result<()> {
    let mut event_redis = redis::Client::open(stream.redis_url.as_str())?.get_connection()?;
    let mut route_redis = redis::Client::open(config.route_redis_url.as_str())?.get_connection()?;
    let stream_key = stream.stream_key.clone();
    let group_id = stream_group_id(&config.push_dispatcher_group_id, &stream);
    let consumer_name =
        redis_streams::consumer_name(&format!("push-dispatcher-{}", stream.kind.as_str()));
    redis_streams::ensure_group(&mut event_redis, &stream_key, &group_id)?;
    let http = Client::new();
    let mut route_cache = HashMap::<String, CachedRoutes>::new();

    loop {
        let events = redis_streams::read_group_events(
            &mut event_redis,
            &stream_key,
            &group_id,
            &consumer_name,
            config.push_dispatcher_batch_size,
            config.stream_consumer_block_ms,
        )?;
        let mut ack_ids = Vec::with_capacity(events.len());
        for event_message in events {
            let outcome = match serde_json::from_str::<ImEvent>(&event_message.payload) {
                Ok(event) => handle.block_on(dispatch_event(
                    &config,
                    &db,
                    &http,
                    &mut route_redis,
                    &mut route_cache,
                    event,
                )),
                Err(error) => {
                    redis_streams::dead_letter(
                        &mut event_redis,
                        &stream_key,
                        &group_id,
                        &event_message,
                        &format!("invalid event json: {error}"),
                        1,
                    )?;
                    Ok(())
                }
            };
            match outcome {
                Ok(()) => {
                    redis_streams::clear_failure(
                        &mut event_redis,
                        &stream_key,
                        &event_message.stream_id,
                    )?;
                    ack_ids.push(event_message.stream_id);
                }
                Err(error) => {
                    tracing::warn!(error = %error, stream_id = %event_message.stream_id, "dispatch event failed; leaving event pending for retry");
                    if redis_streams::record_failure(
                        &mut event_redis,
                        &stream_key,
                        &group_id,
                        &event_message,
                        &error.to_string(),
                    )? {
                        ack_ids.push(event_message.stream_id);
                    }
                }
            }
        }
        redis_streams::ack(&mut event_redis, &stream_key, &group_id, &ack_ids)?;
    }
}

fn stream_group_id(base_group_id: &str, stream: &EventStreamConfig) -> String {
    format!("{base_group_id}-{}", stream.kind.as_str())
}

async fn dispatch_event(
    config: &AppConfig,
    db: &MySqlPool,
    http: &Client,
    redis: &mut redis::Connection,
    route_cache: &mut HashMap<String, CachedRoutes>,
    event: ImEvent,
) -> anyhow::Result<()> {
    let Some(push) = build_push(db, redis, &event).await? else {
        return Ok(());
    };
    let event_id = event.event_id.clone();
    let push_kind = Arc::<str>::from(push.kind);
    let body_data = Arc::new(push.data);
    let route_map = routes_for_users(config, redis, route_cache, &push.user_ids)?;
    let mut batches = HashMap::<String, RouteBatch>::new();
    let mut offline_users = 0_usize;
    for user_id in push.user_ids {
        let routes = route_map.get(&user_id).cloned().unwrap_or_default();
        if routes.is_empty() {
            offline_users += 1;
            continue;
        }
        for route in routes {
            let key = format!("{}\0{}", route.server_id, route.internal_http_url);
            batches
                .entry(key)
                .or_insert_with(|| RouteBatch {
                    route,
                    user_ids: Vec::new(),
                })
                .user_ids
                .push(user_id);
        }
    }
    if offline_users > 0 {
        tracing::debug!(
            count = offline_users,
            event_id = %event_id,
            "skip push for offline users"
        );
    }

    let mut pending = FuturesUnordered::new();
    for batch in batches.into_values() {
        for chunk in batch.user_ids.chunks(INTERNAL_PUSH_BATCH_SIZE) {
            let route = batch.route.clone();
            let user_ids = chunk.to_vec();
            let event_id = event_id.clone();
            let push_kind = Arc::clone(&push_kind);
            let body_data = Arc::clone(&body_data);
            pending.push(async move {
                send_internal_push_batch(
                    config,
                    http,
                    &route,
                    push_kind.as_ref(),
                    body_data.as_ref(),
                    &user_ids,
                )
                .await
                .map_err(|error| {
                    anyhow::anyhow!(
                        "internal websocket batch push failed event_id={} server_id={} count={} error={}",
                        event_id,
                        route.server_id,
                        user_ids.len(),
                        error
                    )
                })
            });
        }
    }
    let mut first_error = None;
    while let Some(result) = pending.next().await {
        if let Err(error) = result {
            tracing::warn!(error = %error, "internal websocket batch push failed");
            if first_error.is_none() {
                first_error = Some(error);
            }
        }
    }
    match first_error {
        Some(error) => Err(error),
        None => Ok(()),
    }
}

async fn build_push(
    db: &MySqlPool,
    redis: &mut redis::Connection,
    event: &ImEvent,
) -> anyhow::Result<Option<PushPlan>> {
    match event.event_type {
        ImEventType::MessageCreated => {
            let Some(message) = event.payload.clone() else {
                return Ok(None);
            };
            let data = serde_json::to_value(&message)?;
            let user_ids = if event.group || message.is_group_chat {
                let Some(group_id) = parse_i64_option(event.group_id.as_deref())
                    .or_else(|| parse_i64_option(message.group_id.as_deref()))
                else {
                    return Ok(None);
                };
                load_group_members_cached(
                    redis,
                    db,
                    group_id,
                    "push_dispatcher.load_group_members.message",
                )
                .await?
            } else {
                distinct([
                    parse_i64_option(event.sender_id.as_deref())
                        .or_else(|| parse_i64_option(Some(&message.sender_id))),
                    parse_i64_option(event.receiver_id.as_deref())
                        .or_else(|| parse_i64_option(message.receiver_id.as_deref())),
                ])
            };
            Ok(Some(PushPlan {
                kind: "MESSAGE".to_string(),
                data,
                user_ids,
            }))
        }
        ImEventType::MessageRead => {
            let Some(receipt) = event.read_receipt.clone() else {
                return Ok(None);
            };
            let data = serde_json::to_value(&receipt)?;
            let user_ids = if event.group {
                let Some(group_id) = parse_i64_option(event.group_id.as_deref()) else {
                    return Ok(None);
                };
                load_group_members_cached(
                    redis,
                    db,
                    group_id,
                    "push_dispatcher.load_group_members.read_receipt",
                )
                .await?
            } else {
                distinct([
                    parse_i64_option(Some(&receipt.reader_id)),
                    parse_i64_option(event.target_user_id.as_deref())
                        .or_else(|| parse_i64_option(receipt.to_user_id.as_deref())),
                ])
            };
            Ok(Some(PushPlan {
                kind: "READ_RECEIPT".to_string(),
                data,
                user_ids,
            }))
        }
        ImEventType::MessageRecalled | ImEventType::MessageDeleted => {
            let Some(message) = event.payload.clone() else {
                return Ok(None);
            };
            let data = serde_json::to_value(&message)?;
            let user_ids = if event.group || message.is_group_chat {
                let Some(group_id) = parse_i64_option(event.group_id.as_deref())
                    .or_else(|| parse_i64_option(message.group_id.as_deref()))
                else {
                    return Ok(None);
                };
                load_group_members_cached(
                    redis,
                    db,
                    group_id,
                    "push_dispatcher.load_group_members.status",
                )
                .await?
            } else {
                distinct([
                    parse_i64_option(event.sender_id.as_deref())
                        .or_else(|| parse_i64_option(Some(&message.sender_id))),
                    parse_i64_option(event.receiver_id.as_deref())
                        .or_else(|| parse_i64_option(message.receiver_id.as_deref())),
                ])
            };
            Ok(Some(PushPlan {
                kind: "MESSAGE_STATUS_CHANGED".to_string(),
                data,
                user_ids,
            }))
        }
        ImEventType::FriendRequestCreated | ImEventType::FriendRequestAccepted => {
            let kind = match event.event_type {
                ImEventType::FriendRequestCreated => "FRIEND_REQUEST",
                _ => "FRIEND_ACCEPTED",
            };
            let data = serde_json::to_value(event)?;
            let mut user_ids = Vec::new();
            if let Some(target) = parse_i64_option(event.target_user_id.as_deref()) {
                user_ids.push(target);
            }
            if user_ids.is_empty() {
                return Ok(None);
            }
            Ok(Some(PushPlan {
                kind: kind.to_string(),
                data,
                user_ids,
            }))
        }
        ImEventType::MomentNew | ImEventType::MomentLike | ImEventType::MomentComment => Ok(None),
    }
}

async fn send_internal_push_batch(
    config: &AppConfig,
    http: &Client,
    route: &UserRoute,
    kind: &str,
    data: &Value,
    user_ids: &[i64],
) -> anyhow::Result<()> {
    if user_ids.is_empty() {
        return Ok(());
    }
    let path = "/api/im/internal/push/batch";
    let body = serialize_internal_push_batch_request(kind, data, user_ids)?;
    let headers = auth_api::internal_signature_headers("POST", path, &body, config)?;
    let response = http
        .post(format!(
            "{}{}",
            route.internal_http_url.trim_end_matches('/'),
            path
        ))
        .headers(headers)
        .header("Content-Type", "application/json")
        .body(body)
        .send()
        .await?;
    if !response.status().is_success() {
        anyhow::bail!("im-server returned {}", response.status());
    }
    Ok(())
}

fn serialize_internal_push_batch_request(
    kind: &str,
    data: &Value,
    user_ids: &[i64],
) -> anyhow::Result<Vec<u8>> {
    serde_json::to_vec(&InternalPushBatchRequest {
        user_ids: user_ids.to_vec(),
        kind: kind.to_string(),
        data: data.clone(),
    })
    .map_err(Into::into)
}

fn routes_for_users(
    config: &AppConfig,
    redis: &mut redis::Connection,
    route_cache: &mut HashMap<String, CachedRoutes>,
    user_ids: &[i64],
) -> anyhow::Result<HashMap<i64, Vec<UserRoute>>> {
    let now = time::now_ms();
    let cache_ttl_ms = config.route_cache_ttl_ms.max(100);
    let mut result = HashMap::with_capacity(user_ids.len());
    let mut misses = Vec::<(i64, String)>::new();

    for user_id in user_ids {
        let user_key = user_id.to_string();
        if let Some(cached) = route_cache.get(&user_key) {
            if cached.valid_at(now, cache_ttl_ms) {
                result.insert(*user_id, cached.routes.clone());
                continue;
            }
        }
        misses.push((*user_id, user_key));
    }

    if !misses.is_empty() {
        let mut pipe = redis::pipe();
        for (_, user_key) in &misses {
            pipe.cmd("HGET").arg(&config.route_users_key).arg(user_key);
        }
        let raws: Vec<Option<Vec<u8>>> = pipe.query(redis)?;
        for ((user_id, user_key), raw) in misses.into_iter().zip(raws) {
            let routes = parse_user_routes(raw.as_deref(), config);
            if routes.is_empty() {
                route_cache.remove(&user_key);
            } else {
                route_cache.insert(
                    user_key,
                    CachedRoutes {
                        routes: routes.clone(),
                        cached_at_ms: now,
                    },
                );
            }
            result.insert(user_id, routes);
        }
    }

    if route_cache.len() > config.push_dispatcher_batch_size.max(1000) * 10 {
        route_cache.retain(|_, value| value.valid_at(now, cache_ttl_ms));
    }
    Ok(result)
}

async fn load_group_members(db: &MySqlPool, group_id: i64) -> anyhow::Result<Vec<i64>> {
    let rows: Vec<i64> = sqlx::query_scalar(
        "SELECT user_id FROM service_group_service_db.im_group_member WHERE group_id = ? AND status = 1",
    )
    .bind(group_id)
    .fetch_all(db)
    .await?;
    Ok(distinct(rows.into_iter().map(Some)))
}

async fn load_group_members_cached(
    redis: &mut redis::Connection,
    db: &MySqlPool,
    group_id: i64,
    operation: &'static str,
) -> anyhow::Result<Vec<i64>> {
    let key = format!("im:cache:group_members:{group_id}");
    if let Some(members) = local_cache::get_i64_vec(&key) {
        return Ok(members);
    }
    let lock = local_cache::key_lock(&key);
    let _guard = lock.lock().await;
    if let Some(members) = local_cache::get_i64_vec(&key) {
        return Ok(members);
    }
    let cached: Option<String> = redis.get(&key).ok().flatten();
    if let Some(raw) = cached {
        if let Ok(members) = serde_json::from_str::<Vec<i64>>(&raw) {
            local_cache::set_i64_vec(&key, members.clone());
            return Ok(members);
        }
    }
    let members = observability::db_query(operation, load_group_members(db, group_id)).await?;
    local_cache::set_i64_vec(&key, members.clone());
    if let Ok(raw) = serde_json::to_string(&members) {
        let result: redis::RedisResult<()> =
            redis.set_ex(&key, raw, GROUP_MEMBERS_CACHE_TTL_SECONDS);
        if let Err(error) = result {
            tracing::warn!(key = %key, error = %error, "failed to cache push group members");
        }
    }
    Ok(members)
}

fn parse_i64_option(value: Option<&str>) -> Option<i64> {
    value?.trim().parse::<i64>().ok()
}

fn distinct(values: impl IntoIterator<Item = Option<i64>>) -> Vec<i64> {
    let mut seen = BTreeSet::new();
    values
        .into_iter()
        .flatten()
        .filter(|value| seen.insert(*value))
        .collect()
}

struct PushPlan {
    kind: String,
    data: Value,
    user_ids: Vec<i64>,
}

#[derive(Debug, Clone)]
struct CachedRoutes {
    routes: Vec<UserRoute>,
    cached_at_ms: i64,
}

impl CachedRoutes {
    fn valid_at(&self, now: i64, cache_ttl_ms: i64) -> bool {
        now - self.cached_at_ms <= cache_ttl_ms
            && self
                .routes
                .iter()
                .all(|route| route.expires_at_epoch_ms > now)
    }
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
struct InternalPushBatchRequest {
    pub user_ids: Vec<i64>,
    #[serde(rename = "type")]
    pub kind: String,
    pub data: Value,
}

struct RouteBatch {
    route: UserRoute,
    user_ids: Vec<i64>,
}

#[cfg(test)]
mod tests {
    use super::serialize_internal_push_batch_request;
    use serde_json::{json, Value};
    use std::error::Error;

    #[test]
    fn should_serialize_shared_batch_payload_once() -> Result<(), Box<dyn Error>> {
        let body = serialize_internal_push_batch_request(
            "MESSAGE",
            &json!({
                "messageId": "1",
                "content": "hello"
            }),
            &[7, 8],
        )?;
        let payload: Value = serde_json::from_slice(&body)?;
        if payload.get("type") != Some(&json!("MESSAGE")) {
            return Err("batch type should be preserved".into());
        }
        if payload.get("userIds") != Some(&json!([7, 8])) {
            return Err("batch userIds should be serialized once".into());
        }
        if payload.pointer("/data/content").and_then(Value::as_str) != Some("hello") {
            return Err("shared data should remain intact".into());
        }
        Ok(())
    }
}
