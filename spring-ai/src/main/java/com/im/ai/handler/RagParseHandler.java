package com.im.ai.handler;

import org.springframework.ai.document.Document;
import org.springframework.ai.reader.tika.TikaDocumentReader;
import org.springframework.ai.transformer.splitter.TokenTextSplitter;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.io.InputStreamResource;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.io.ByteArrayInputStream;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

@Component
public class RagParseHandler {

    private static final Logger LOG = LoggerFactory.getLogger(RagParseHandler.class);

    private final StringRedisTemplate redis;
    private final Path storageBaseDir;

    public RagParseHandler(
            StringRedisTemplate redis,
            @Value("${IM_AI_STORAGE_BASE_DIR:/data/im-files}") String storageBaseDir) {
        this.redis = redis;
        this.storageBaseDir = Path.of(storageBaseDir).toAbsolutePath().normalize();
    }

    public void handle(Map<String, String> fields) {
        String docId = fields.getOrDefault("docId", "");
        String userId = fields.getOrDefault("userId", "");
        String groupId = fields.getOrDefault("groupId", "");
        String ossUrl = fields.getOrDefault("ossUrl", "");

        LOG.info("Starting RAG parse document={}", docId);

        try {
            // 1. Download document
            byte[] fileData = readLocalFile(ossUrl);

            // 2. Parse with Spring AI TikaDocumentReader
            var resource = new InputStreamResource(new ByteArrayInputStream(fileData));
            TikaDocumentReader reader = new TikaDocumentReader(resource);
            List<Document> documents = reader.read();

            // 3. Split with Spring AI TokenTextSplitter
            TokenTextSplitter splitter = TokenTextSplitter.builder()
                    .withChunkSize(800)
                    .withMinChunkSizeChars(350)
                    .withKeepSeparator(true)
                    .build();
            List<Document> chunks = splitter.apply(documents);

            LOG.info("Parsed RAG document={} documents={} chunks={}",
                    docId, documents.size(), chunks.size());

            // 4. Store chunks in Redis Hash
            for (int i = 0; i < chunks.size(); i++) {
                String key = "im:ai:doc:" + docId + ":chunk:" + i;
                Map<String, String> chunkData = new HashMap<>();
                chunkData.put("content", chunks.get(i).getText());
                chunkData.put("userId", userId);
                chunkData.put("index", String.valueOf(i));
                redis.opsForHash().putAll(key, chunkData);
                redis.expire(key, Duration.ofDays(30));
            }

            // 5. Update doc metadata
            Map<String, String> meta = new HashMap<>();
            meta.put("chunkCount", String.valueOf(chunks.size()));
            meta.put("parseStatus", "done");
            meta.put("userId", userId);
            meta.put("groupId", groupId);
            String metaKey = "im:ai:doc:" + docId + ":meta";
            redis.opsForHash().putAll(metaKey, meta);
            redis.expire(metaKey, Duration.ofDays(30));
            String userIndex = "im:ai:docs:user:" + userId;
            redis.opsForSet().add(userIndex, docId);
            redis.expire(userIndex, Duration.ofDays(30));
            if (!groupId.isBlank()) {
                String groupIndex = "im:ai:docs:group:" + groupId;
                redis.opsForSet().add(groupIndex, docId);
                redis.expire(groupIndex, Duration.ofDays(30));
            }

            LOG.info("Completed RAG parse document={} chunks={}", docId, chunks.size());

        } catch (Exception e) {
            LOG.warn("RAG parse failed document={} error={}", docId, e.getClass().getSimpleName());
            Map<String, String> meta = new HashMap<>();
            meta.put("parseStatus", "failed");
            redis.opsForHash().putAll("im:ai:doc:" + docId + ":meta", meta);
            throw new IllegalStateException("RAG parse task failed", e);
        }
    }

    private byte[] readLocalFile(String url) throws Exception {
        URI uri = URI.create("http://local" + url);
        if (!"/api/file/download".equals(uri.getPath())) {
            throw new IllegalArgumentException("unsupported knowledge file URL");
        }
        Map<String, String> query = new HashMap<>();
        for (String pair : uri.getRawQuery().split("&")) {
            String[] parts = pair.split("=", 2);
            if (parts.length == 2) {
                query.put(URLDecoder.decode(parts[0], StandardCharsets.UTF_8),
                        URLDecoder.decode(parts[1], StandardCharsets.UTF_8));
            }
        }
        String category = safeSegment(query.get("category"));
        String date = safeSegment(query.get("date"));
        String filename = safeSegment(query.get("filename"));
        Path target = storageBaseDir.resolve(category).resolve(date).resolve(filename).normalize();
        if (!target.startsWith(storageBaseDir) || !Files.isRegularFile(target)) {
            throw new IllegalArgumentException("knowledge file not found");
        }
        long size = Files.size(target);
        if (size <= 0 || size > 20L * 1024L * 1024L) {
            throw new IllegalArgumentException("knowledge file size is invalid");
        }
        return Files.readAllBytes(target);
    }

    private String safeSegment(String value) {
        if (value == null || !value.matches("[A-Za-z0-9._-]+") || value.contains("..")) {
            throw new IllegalArgumentException("invalid knowledge file path");
        }
        return value;
    }
}
