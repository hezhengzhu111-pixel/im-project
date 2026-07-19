use redis::streams::{StreamAutoClaimOptions, StreamAutoClaimReply, StreamReadReply};
use redis::Commands;

const PAYLOAD_FIELD: &str = "payload";
const CLAIM_MIN_IDLE_MS: u64 = 60_000;
const MAX_DELIVERY_ATTEMPTS: i64 = 5;

#[derive(Debug)]
pub struct StreamEvent {
    pub stream_id: String,
    pub payload: String,
}

pub fn consumer_name(role: &str) -> String {
    let key = format!(
        "IM_STREAM_{}_CONSUMER_NAME",
        role.to_ascii_uppercase().replace('-', "_")
    );
    std::env::var(key)
        .ok()
        .filter(|value| !value.trim().is_empty())
        .unwrap_or_else(|| format!("api-server-rs-{role}"))
}

pub fn ensure_group(
    redis: &mut redis::Connection,
    stream: &str,
    group: &str,
) -> anyhow::Result<()> {
    let result: redis::RedisResult<redis::Value> = redis::cmd("XGROUP")
        .arg("CREATE")
        .arg(stream)
        .arg(group)
        .arg("0")
        .arg("MKSTREAM")
        .query(redis);
    match result {
        Ok(_) => Ok(()),
        Err(error) if error.to_string().contains("BUSYGROUP") => Ok(()),
        Err(error) => Err(error.into()),
    }
}

pub fn read_group_events(
    redis: &mut redis::Connection,
    stream: &str,
    group: &str,
    consumer: &str,
    count: usize,
    block_ms: u64,
) -> redis::RedisResult<Vec<StreamEvent>> {
    loop {
        let pending = read_group_events_from(redis, stream, group, consumer, count, 0, "0")?;
        if pending.is_empty() {
            break;
        }
        let (stale_ids, ready) = split_stale_events(pending);
        if !stale_ids.is_empty() {
            ack_stale(redis, stream, group, &stale_ids)?;
        }
        if !ready.is_empty() {
            return Ok(ready);
        }
        if stale_ids.is_empty() {
            break;
        }
    }
    let claimed: StreamAutoClaimReply = redis.xautoclaim_options(
        stream,
        group,
        consumer,
        CLAIM_MIN_IDLE_MS,
        "0-0",
        StreamAutoClaimOptions::default().count(count.max(1)),
    )?;
    let claimed = claimed
        .claimed
        .into_iter()
        .map(|id| {
            let payload = id.get::<String>(PAYLOAD_FIELD).unwrap_or_default();
            StreamEvent {
                stream_id: id.id,
                payload,
            }
        })
        .collect::<Vec<_>>();
    let (stale_ids, ready) = split_stale_events(claimed);
    if !stale_ids.is_empty() {
        ack_stale(redis, stream, group, &stale_ids)?;
    }
    if !ready.is_empty() {
        return Ok(ready);
    }
    read_group_events_from(redis, stream, group, consumer, count, block_ms, ">")
}

pub fn append_event_once_cmd(
    pipe: &mut redis::Pipeline,
    stream_key: &str,
    stream_max_len: usize,
    event_id: &str,
    conversation_id: &str,
    payload: &str,
) {
    pipe.cmd("EVAL")
        .arg("if redis.call('EXISTS',KEYS[1])==1 then return '' end; local id=redis.call('XADD',ARGV[1],'MAXLEN','~',ARGV[2],'*','eventId',ARGV[3],'conversationId',ARGV[4],'payload',ARGV[5]); redis.call('SET',KEYS[1],'1','EX',604800); return id")
        .arg(1)
        .arg(format!("{stream_key}:published:{event_id}"))
        .arg(stream_key)
        .arg(stream_max_len.max(1))
        .arg(event_id)
        .arg(conversation_id)
        .arg(payload)
        .ignore();
}

pub fn clear_failure(
    redis: &mut redis::Connection,
    stream: &str,
    stream_id: &str,
) -> redis::RedisResult<()> {
    let _: i64 = redis.hdel(failure_key(stream), stream_id)?;
    Ok(())
}

pub fn record_failure(
    redis: &mut redis::Connection,
    stream: &str,
    group: &str,
    event: &StreamEvent,
    error: &str,
) -> redis::RedisResult<bool> {
    let attempts: i64 = redis.hincr(failure_key(stream), &event.stream_id, 1_i64)?;
    if attempts < MAX_DELIVERY_ATTEMPTS {
        return Ok(false);
    }
    dead_letter(redis, stream, group, event, error, attempts)?;
    clear_failure(redis, stream, &event.stream_id)?;
    Ok(true)
}

pub fn dead_letter(
    redis: &mut redis::Connection,
    stream: &str,
    group: &str,
    event: &StreamEvent,
    error: &str,
    attempts: i64,
) -> redis::RedisResult<()> {
    let error = error.chars().take(500).collect::<String>();
    let _: String = redis::cmd("XADD")
        .arg(format!("{stream}:dlq"))
        .arg("MAXLEN")
        .arg("~")
        .arg(10_000)
        .arg("*")
        .arg("sourceStream")
        .arg(stream)
        .arg("sourceGroup")
        .arg(group)
        .arg("sourceId")
        .arg(&event.stream_id)
        .arg("attempts")
        .arg(attempts)
        .arg(PAYLOAD_FIELD)
        .arg(&event.payload)
        .arg("error")
        .arg(error)
        .query(redis)?;
    Ok(())
}

fn failure_key(stream: &str) -> String {
    format!("{stream}:delivery-attempts")
}

pub fn ack(
    redis: &mut redis::Connection,
    stream: &str,
    group: &str,
    stream_ids: &[String],
) -> redis::RedisResult<()> {
    if stream_ids.is_empty() {
        return Ok(());
    }
    let acknowledged: i64 = redis::cmd("XACK")
        .arg(stream)
        .arg(group)
        .arg(stream_ids)
        .query(redis)?;
    tracing::debug!(stream, group, acknowledged, "acked redis stream messages");
    Ok(())
}

fn read_group_events_from(
    redis: &mut redis::Connection,
    stream: &str,
    group: &str,
    consumer: &str,
    count: usize,
    block_ms: u64,
    start_id: &str,
) -> redis::RedisResult<Vec<StreamEvent>> {
    let mut cmd = redis::cmd("XREADGROUP");
    cmd.arg("GROUP").arg(group).arg(consumer);
    cmd.arg("COUNT").arg(count.max(1));
    if block_ms > 0 {
        cmd.arg("BLOCK").arg(block_ms);
    }
    cmd.arg("STREAMS").arg(stream).arg(start_id);

    let reply: StreamReadReply = cmd.query(redis)?;
    let mut events = Vec::new();
    for key in reply.keys {
        for id in key.ids {
            let payload = id.get::<String>(PAYLOAD_FIELD).unwrap_or_default();
            events.push(StreamEvent {
                stream_id: id.id,
                payload,
            });
        }
    }
    Ok(events)
}

fn split_stale_events(events: Vec<StreamEvent>) -> (Vec<String>, Vec<StreamEvent>) {
    let mut stale_ids = Vec::new();
    let mut ready = Vec::new();
    for event in events {
        if event.payload.is_empty() {
            stale_ids.push(event.stream_id);
        } else {
            ready.push(event);
        }
    }
    (stale_ids, ready)
}

fn ack_stale(
    redis: &mut redis::Connection,
    stream: &str,
    group: &str,
    stale_ids: &[String],
) -> redis::RedisResult<()> {
    let acknowledged: i64 = redis::cmd("XACK")
        .arg(stream)
        .arg(group)
        .arg(stale_ids)
        .query(redis)?;
    tracing::warn!(
        stream,
        group,
        stale_count = stale_ids.len(),
        acknowledged,
        "acked stale redis stream pending entries"
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn should_split_stale_stream_events() -> Result<(), &'static str> {
        let events = vec![
            StreamEvent {
                stream_id: "1-0".to_string(),
                payload: String::new(),
            },
            StreamEvent {
                stream_id: "2-0".to_string(),
                payload: "{}".to_string(),
            },
        ];

        let (stale, ready) = split_stale_events(events);

        if stale.len() != 1 || stale.first().map(String::as_str) != Some("1-0") {
            return Err("stale stream id should be collected");
        }
        if ready.len() != 1 || ready.first().map(|event| event.payload.as_str()) != Some("{}") {
            return Err("non-empty payload should remain ready");
        }
        Ok(())
    }
}
