package com.im.ai.security;

import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.util.HexFormat;

/** Distributed nonce cache shared by every Spring AI instance. */
@Component
public class NonceCache {

    private final StringRedisTemplate redis;

    public NonceCache(StringRedisTemplate redis) {
        this.redis = redis;
    }

    public boolean tryClaim(String nonce, long ttlMs) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256")
                    .digest(nonce.getBytes(StandardCharsets.UTF_8));
            String key = "im:internal:nonce:" + HexFormat.of().formatHex(digest);
            Boolean claimed = redis.opsForValue().setIfAbsent(
                    key, "1", Duration.ofMillis(Math.max(ttlMs, 1)));
            return Boolean.TRUE.equals(claimed);
        } catch (Exception error) {
            throw new IllegalStateException("nonce claim failed", error);
        }
    }
}
