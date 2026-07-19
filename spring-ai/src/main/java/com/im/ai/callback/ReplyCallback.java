package com.im.ai.callback;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.web.reactive.function.client.WebClient;

import java.util.Map;

@Component
public class ReplyCallback {

    private static final Logger LOG = LoggerFactory.getLogger(ReplyCallback.class);

    private final String apiServerUrl;
    private final String internalSecret;
    private final WebClient webClient;
    private final ObjectMapper objectMapper;

    public ReplyCallback(
            @Value("${im.api-server.url}") String apiServerUrl,
            @Value("${im.internal.secret}") String internalSecret) {
        this.apiServerUrl = apiServerUrl;
        this.internalSecret = internalSecret;
        this.webClient = WebClient.builder().build();
        this.objectMapper = new ObjectMapper();
    }

    public void sendReply(long taskId, String conversationId, String content,
                          long personaUserId, String provider, String model) {
        try {
            Map<String, Object> body = Map.of(
                "taskId", taskId,
                "conversationId", conversationId,
                "content", content,
                "personaUserId", personaUserId,
                "provider", provider != null ? provider : "",
                "model", model != null ? model : ""
            );
            byte[] bodyBytes = objectMapper.writeValueAsBytes(body);
            String path = "/api/ai/internal/reply";

            var headers = HmacSigner.signRequest("POST", path, bodyBytes, internalSecret);
            var request = webClient.post()
                    .uri(apiServerUrl + path);

            for (var entry : headers.entrySet()) {
                request.header(entry.getKey(), entry.getValue());
            }

            request.bodyValue(bodyBytes)
                    .retrieve()
                    .toBodilessEntity()
                    .block(java.time.Duration.ofSeconds(10));

            LOG.info("Delivered AI reply callback task={}", taskId);
        } catch (Exception e) {
            LOG.warn("AI reply callback failed task={} error={}",
                    taskId, e.getClass().getSimpleName());
            throw new IllegalStateException("AI reply callback failed", e);
        }
    }

    public void updateDocStatus(long docId, String parseStatus) {
        // Placeholder: could call a Rust endpoint to update parse status
        LOG.info("RAG document status updated document={} status={}", docId, parseStatus);
    }
}
