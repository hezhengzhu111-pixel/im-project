package com.im.ai.handler;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.im.ai.callback.ReplyCallback;
import com.im.ai.service.ChatClientService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;

import java.util.List;
import java.util.Map;

@Component
public class AutoReplyHandler {

    private static final Logger LOG = LoggerFactory.getLogger(AutoReplyHandler.class);

    private final ReplyCallback callback;
    private final ChatClientService chatClientService;
    private final ObjectMapper objectMapper;

    public AutoReplyHandler(ReplyCallback callback, ChatClientService chatClientService) {
        this.callback = callback;
        this.chatClientService = chatClientService;
        this.objectMapper = new ObjectMapper();
    }

    @SuppressWarnings("unchecked")
    public void handle(Map<String, String> fields) {
        String conversationId = fields.getOrDefault("conversationId", "");
        String userIdStr = fields.getOrDefault("userId", "0");
        String taskIdStr = fields.getOrDefault("taskId", "0");
        String provider = fields.getOrDefault("provider", "deepseek");
        String apiKey = fields.getOrDefault("key", "");
        String messagesJson = fields.getOrDefault("messages", "[]");
        String persona = fields.getOrDefault("persona", "");

        long userId = Long.parseLong(userIdStr);
        long taskId = Long.parseLong(taskIdStr);

        LOG.info("Starting auto-reply task={} user={}", taskId, userId);

        try {
            List<Map<String, String>> messages = objectMapper.readValue(messagesJson, List.class);
            String systemPrompt = buildPersonaPrompt(persona);
            String history = buildChatHistory(messages, userIdStr);

            var chatClient = chatClientService.forUser(provider, apiKey);

            String reply = chatClient.prompt()
                    .system(systemPrompt)
                    .user(history)
                    .call()
                    .content();

            if (reply == null || reply.trim().isEmpty()) {
                LOG.warn("Auto-reply returned empty content task={}", taskId);
                return;
            }

            callback.sendReply(taskId, conversationId, reply.trim(), userId, provider, "default");
            LOG.info("Completed auto-reply task={}", taskId);

        } catch (Exception e) {
            LOG.warn("Auto-reply task failed task={} error={}", taskId, e.getClass().getSimpleName());
            throw new IllegalStateException("auto reply task failed", e);
        }
    }

    @SuppressWarnings("unchecked")
    private String buildChatHistory(List<Map<String, String>> messages, String selfId) {
        StringBuilder sb = new StringBuilder();
        sb.append("以下是最近的聊天记录，你需要扮演角色回复最后一条消息。\n\n");
            for (Map<String, String> msg : messages) {
                String senderId = msg.getOrDefault("senderId", "unknown");
                String senderName = msg.getOrDefault("senderName", "");
                String content = msg.getOrDefault("content", "");
                if (content.isBlank()) continue;

            String name = senderName;
            if (name == null || name.isBlank()) {
                if (String.valueOf(selfId).equals(senderId)) {
                    name = "你";
                } else {
                    name = "对方";
                }
            }

            if (String.valueOf(selfId).equals(senderId)) {
                sb.append(name).append("（你）：").append(content).append("\n");
            } else {
                sb.append(name).append("：").append(content).append("\n");
            }
        }
        sb.append("\n请用自然的口语回复，50字以内：");
        return sb.toString();
    }

    private String buildPersonaPrompt(String persona) {
        if (persona != null && !persona.isBlank()) {
            return persona + "\n\n用中文回复。参考聊天记录中的角色定位，自然地回复。";
        }
        return "你是一个友好的聊天助手。参考聊天记录中的角色定位，自然地回复。用中文回复。";
    }
}
