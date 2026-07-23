package com.im.ai.config;

import com.im.ai.task.TaskConsumer;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.data.redis.connection.RedisConnectionFactory;
import org.springframework.data.redis.connection.stream.Consumer;
import org.springframework.data.redis.connection.stream.MapRecord;
import org.springframework.data.redis.connection.stream.ReadOffset;
import org.springframework.data.redis.connection.stream.StreamOffset;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.stream.StreamMessageListenerContainer;

import java.time.Duration;
import java.util.UUID;

@Configuration
public class RedisConfig {

    private static final String TASK_STREAM_KEY = "im:ai:tasks";
    private static final String CONSUMER_GROUP = "im-spring-ai-workers";
    private static final String CONSUMER_NAME = resolveConsumerName();

    public static String consumerName() {
        return CONSUMER_NAME;
    }

    private static String resolveConsumerName() {
        String configured = System.getenv("IM_AI_CONSUMER_NAME");
        if (configured != null && !configured.isBlank()) {
            return configured.trim();
        }
        String host = System.getenv().getOrDefault("HOSTNAME", "ai-worker");
        return host + "-" + UUID.randomUUID();
    }

    @Bean
    public StreamMessageListenerContainer<String, MapRecord<String, String, String>> streamContainer(
            RedisConnectionFactory connectionFactory,
            TaskConsumer listener) {

        try {
            var template = new StringRedisTemplate(connectionFactory);
            template.afterPropertiesSet();
            template.opsForStream()
                    .createGroup(TASK_STREAM_KEY, ReadOffset.from("0-0"), CONSUMER_GROUP);
        } catch (Exception e) {
            if (!isExistingGroupError(e)) {
                throw new IllegalStateException("Unable to initialize AI task consumer group", e);
            }
        }

        var options = StreamMessageListenerContainer
                .StreamMessageListenerContainerOptions
                .builder()
                .pollTimeout(Duration.ofSeconds(5))
                .serializer(new org.springframework.data.redis.serializer.StringRedisSerializer())
                .build();

        var container = StreamMessageListenerContainer
                .<String, MapRecord<String, String, String>>create(connectionFactory, options);

        var request = StreamMessageListenerContainer.StreamReadRequest
                .builder(StreamOffset.create(TASK_STREAM_KEY, ReadOffset.lastConsumed()))
                .consumer(Consumer.from(CONSUMER_GROUP, CONSUMER_NAME))
                .autoAcknowledge(false)
                .cancelOnError(err -> false)
                .build();

        container.register(request, listener);
        container.start();

        return container;
    }

    private static boolean isExistingGroupError(Throwable error) {
        Throwable current = error;
        while (current != null) {
            String message = current.getMessage();
            if (message != null && message.contains("BUSYGROUP")) {
                return true;
            }
            current = current.getCause();
        }
        return false;
    }
}
