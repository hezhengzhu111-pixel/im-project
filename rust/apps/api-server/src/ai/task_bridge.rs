use crate::ai::crypto;
use crate::config::AppConfig;
use crate::error::AppError;
use redis::aio::ConnectionManager;
use serde_json::{json, Map, Value};

const TASK_OWNER_TTL_SECONDS: u64 = 600;

#[derive(Debug, Default)]
pub enum TaskType {
    #[default]
    Summary,
    AutoReply,
    RagParse,
    RagQuery,
}

impl TaskType {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Summary => "summary",
            Self::AutoReply => "auto_reply",
            Self::RagParse => "rag_parse",
            Self::RagQuery => "rag_query",
        }
    }
}

#[derive(Debug, Default)]
pub struct TaskPayload {
    pub task_type: TaskType,
    pub user_id: i64,
    pub conversation_id: Option<String>,
    pub provider: Option<String>,
    pub decrypted_key: Option<String>,
    pub messages_json: Option<String>,
    pub persona: Option<String>,
    pub task_id: Option<i64>,
    pub doc_id: Option<i64>,
    pub oss_url: Option<String>,
    pub query: Option<String>,
    pub group_id: Option<i64>,
}

pub async fn enqueue_task(
    redis: &mut ConnectionManager,
    config: &AppConfig,
    payload: TaskPayload,
) -> Result<i64, AppError> {
    let task_id = payload.task_id.unwrap_or(0);
    let mut fields: Vec<(String, String)> = Vec::new();

    fields.push((
        "taskType".to_string(),
        payload.task_type.as_str().to_string(),
    ));
    fields.push(("userId".to_string(), payload.user_id.to_string()));
    fields.push(("taskId".to_string(), task_id.to_string()));

    if let Some(ref conv) = payload.conversation_id {
        fields.push(("conversationId".to_string(), conv.clone()));
    }
    let mut secure = Map::new();
    insert_secure(&mut secure, "provider", payload.provider.as_deref());
    insert_secure(&mut secure, "key", payload.decrypted_key.as_deref());
    insert_secure(&mut secure, "messages", payload.messages_json.as_deref());
    insert_secure(&mut secure, "persona", payload.persona.as_deref());
    if let Some(doc_id) = payload.doc_id {
        fields.push(("docId".to_string(), doc_id.to_string()));
    }
    if let Some(ref oss) = payload.oss_url {
        fields.push(("ossUrl".to_string(), oss.clone()));
    }
    insert_secure(&mut secure, "query", payload.query.as_deref());
    if let Some(group_id) = payload.group_id {
        fields.push(("groupId".to_string(), group_id.to_string()));
    }
    if !secure.is_empty() {
        let master_key = crypto::load_master_key(&config.ai_encryption_key_base64)?;
        let plaintext = serde_json::to_string(&secure)?;
        fields.push((
            "securePayload".to_string(),
            crypto::encrypt(&plaintext, &master_key)?,
        ));
    }

    let mut cmd = redis::cmd("XADD");
    cmd.arg(&config.ai_task_stream_key)
        .arg("MAXLEN")
        .arg("~")
        .arg("10000")
        .arg("*");
    for (k, v) in &fields {
        cmd.arg(k).arg(v);
    }

    let _stream_id: String = cmd
        .query_async(redis)
        .await
        .map_err(|e| AppError::Upstream(format!("failed to enqueue AI task: {e}")))?;

    if task_id > 0 {
        redis::cmd("SETEX")
            .arg(format!("im:ai:task:owner:{task_id}"))
            .arg(TASK_OWNER_TTL_SECONDS)
            .arg(payload.user_id)
            .query_async::<()>(redis)
            .await
            .map_err(|e| AppError::Upstream(format!("failed to store AI task owner: {e}")))?;
    }

    Ok(task_id)
}

fn insert_secure(fields: &mut Map<String, Value>, name: &str, value: Option<&str>) {
    if let Some(value) = value {
        fields.insert(name.to_string(), json!(value));
    }
}

pub fn serialize_messages(messages: &[Value]) -> String {
    serde_json::to_string(messages).unwrap_or_else(|_| "[]".to_string())
}
