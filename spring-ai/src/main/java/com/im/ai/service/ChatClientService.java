package com.im.ai.service;

import org.springframework.ai.chat.client.ChatClient;
import org.springframework.ai.openai.OpenAiChatModel;
import org.springframework.ai.openai.OpenAiChatOptions;
import org.springframework.ai.openai.api.OpenAiApi;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

import java.util.Map;
import java.util.Locale;

@Service
public class ChatClientService {

    private static final Logger LOG = LoggerFactory.getLogger(ChatClientService.class);

    private static final Map<String, String> PROVIDER_BASE_URLS = Map.of(
            "deepseek", "https://api.deepseek.com",
            "openai", "https://api.openai.com",
            "minimax", "https://api.minimax.io"
    );

    public ChatClientService() {
    }

    public ChatClient forUser(String provider, String apiKey) {
        return forUser(provider, apiKey, null);
    }

    public ChatClient forUser(String provider, String apiKey, String modelName) {
        String normalizedProvider = provider == null
                ? ""
                : provider.trim().toLowerCase(Locale.ROOT);
        String baseUrl = PROVIDER_BASE_URLS.get(normalizedProvider);
        if (baseUrl == null) {
            throw new IllegalArgumentException("unsupported AI provider");
        }

        LOG.debug("Creating isolated AI client provider={}", normalizedProvider);

        var api = OpenAiApi.builder()
                .baseUrl(baseUrl)
                .apiKey(apiKey)
                .build();

        var optionsBuilder = OpenAiChatOptions.builder()
                .temperature(0.7)
                .maxTokens(4096);

        optionsBuilder.model(modelName != null && !modelName.isBlank()
                ? modelName : getDefaultModel(normalizedProvider));

        var chatModel = OpenAiChatModel.builder()
                .openAiApi(api)
                .defaultOptions(optionsBuilder.build())
                .build();

        return ChatClient.builder(chatModel).build();
    }

    private static String getDefaultModel(String provider) {
        return switch (provider.toLowerCase(Locale.ROOT)) {
            case "deepseek" -> "deepseek-chat";
            case "minimax" -> "MiniMax-M2.7";
            case "openai" -> "gpt-4o-mini";
            default -> throw new IllegalArgumentException("unsupported AI provider");
        };
    }
}
