package com.im.ai.task;

import com.im.ai.config.RedisConfig;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.data.domain.Range;
import org.springframework.data.redis.connection.stream.RecordId;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.StreamOperations;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.time.Duration;

/** Recovers tasks abandoned by crashed worker instances. */
@Component
public class PendingTaskReclaimer {

    private static final Logger LOG = LoggerFactory.getLogger(PendingTaskReclaimer.class);
    private static final String TASK_STREAM_KEY = "im:ai:tasks";
    private static final String CONSUMER_GROUP = "im-spring-ai-workers";
    private static final Duration MIN_IDLE_TIME = Duration.ofSeconds(60);

    private final StringRedisTemplate redis;
    private final TaskConsumer taskConsumer;

    public PendingTaskReclaimer(StringRedisTemplate redis, TaskConsumer taskConsumer) {
        this.redis = redis;
        this.taskConsumer = taskConsumer;
    }

    @Scheduled(fixedDelayString = "${IM_AI_RECLAIM_INTERVAL_MS:30000}")
    public void reclaimAbandonedTasks() {
        try {
            StreamOperations<String, String, String> stream = redis.opsForStream();
            var pending = stream.pending(
                    TASK_STREAM_KEY, CONSUMER_GROUP, Range.unbounded(), 100);
            RecordId[] abandonedIds = pending.stream()
                    .filter(message -> message.getElapsedTimeSinceLastDelivery().compareTo(MIN_IDLE_TIME) >= 0)
                    .map(message -> message.getId())
                    .toArray(RecordId[]::new);
            if (abandonedIds.length == 0) {
                return;
            }

            stream.claim(TASK_STREAM_KEY, CONSUMER_GROUP, RedisConfig.consumerName(), MIN_IDLE_TIME, abandonedIds)
                    .forEach(taskConsumer::onMessage);
        } catch (Exception error) {
            LOG.warn("Failed to reclaim abandoned AI tasks: {}", safeError(error));
        }
    }

    private String safeError(Exception error) {
        return error.getClass().getSimpleName();
    }
}
