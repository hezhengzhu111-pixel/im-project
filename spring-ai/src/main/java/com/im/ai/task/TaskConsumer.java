package com.im.ai.task;

import com.im.ai.security.TaskPayloadDecryptor;
import org.springframework.data.redis.connection.stream.MapRecord;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.stream.StreamListener;
import org.springframework.stereotype.Component;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.Map;

@Component
public class TaskConsumer implements StreamListener<String, MapRecord<String, String, String>> {

    private static final Logger LOG = LoggerFactory.getLogger(TaskConsumer.class);

    private static final String TASK_STREAM_KEY = "im:ai:tasks";
    private static final String CONSUMER_GROUP = "im-spring-ai-workers";
    private static final int MAX_ATTEMPTS = 5;

    private final TaskRouter router;
    private final TaskPayloadDecryptor decryptor;
    private final StringRedisTemplate redis;

    public TaskConsumer(TaskRouter router, TaskPayloadDecryptor decryptor, StringRedisTemplate redis) {
        this.router = router;
        this.decryptor = decryptor;
        this.redis = redis;
    }

    @Override
    public void onMessage(MapRecord<String, String, String> message) {
        try {
            Map<String, String> body = decryptor.decrypt(message.getValue());
            router.route(body);
            redis.opsForStream().acknowledge(TASK_STREAM_KEY, CONSUMER_GROUP, message.getId());
            redis.delete("im:ai:task:attempt:" + message.getId().getValue());
        } catch (Exception error) {
            String attemptsKey = "im:ai:task:attempt:" + message.getId().getValue();
            Long attempts = redis.opsForValue().increment(attemptsKey);
            redis.expire(attemptsKey, java.time.Duration.ofDays(1));
            if (attempts != null && attempts >= MAX_ATTEMPTS) {
                redis.opsForStream().add(MapRecord.create("im:ai:tasks:dlq", Map.of(
                        "sourceId", message.getId().getValue(),
                        "error", safeError(error),
                        "taskType", message.getValue().getOrDefault("taskType", "unknown")
                )));
                redis.opsForStream().acknowledge(TASK_STREAM_KEY, CONSUMER_GROUP, message.getId());
                redis.delete(attemptsKey);
            }
            LOG.warn("AI task failed id={} attempt={} error={}",
                    message.getId().getValue(), attempts, safeError(error));
        }
    }

    private String safeError(Exception error) {
        return error.getClass().getSimpleName();
    }
}
