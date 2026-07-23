package com.im.ai.security;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.HashMap;
import java.util.Map;

@Component
public class TaskPayloadDecryptor {

    private static final int NONCE_LENGTH = 12;
    private static final int TAG_BITS = 128;
    private static final TypeReference<Map<String, String>> STRING_MAP = new TypeReference<>() {};

    private final byte[] key;
    private final ObjectMapper objectMapper;

    public TaskPayloadDecryptor(
            @Value("${IM_AI_ENCRYPTION_KEY:}") String encodedKey,
            ObjectMapper objectMapper) {
        this.objectMapper = objectMapper;
        try {
            this.key = Base64.getDecoder().decode(encodedKey.trim());
        } catch (IllegalArgumentException error) {
            throw new IllegalStateException("IM_AI_ENCRYPTION_KEY must be valid base64", error);
        }
        if (key.length != 32) {
            throw new IllegalStateException("IM_AI_ENCRYPTION_KEY must decode to exactly 32 bytes");
        }
    }

    public Map<String, String> decrypt(Map<String, String> source) {
        if (source.containsKey("key") || source.containsKey("apiKey")
                || source.containsKey("messages") || source.containsKey("persona")
                || source.containsKey("query")) {
            throw new IllegalArgumentException("plaintext sensitive AI task fields are forbidden");
        }
        var result = new HashMap<>(source);
        var encrypted = source.get("securePayload");
        if (encrypted == null || encrypted.isBlank()) {
            return result;
        }
        try {
            byte[] payload = Base64.getDecoder().decode(encrypted.trim());
            if (payload.length < NONCE_LENGTH + 16) {
                throw new IllegalArgumentException("encrypted task payload is too short");
            }
            byte[] nonce = java.util.Arrays.copyOfRange(payload, 0, NONCE_LENGTH);
            byte[] ciphertext = java.util.Arrays.copyOfRange(payload, NONCE_LENGTH, payload.length);
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"),
                    new GCMParameterSpec(TAG_BITS, nonce));
            String json = new String(cipher.doFinal(ciphertext), StandardCharsets.UTF_8);
            result.putAll(objectMapper.readValue(json, STRING_MAP));
            result.remove("securePayload");
            return result;
        } catch (IllegalArgumentException error) {
            throw error;
        } catch (Exception error) {
            throw new IllegalArgumentException("AI task payload decryption failed", error);
        }
    }
}
