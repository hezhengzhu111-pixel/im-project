package com.im.ai.task;

import com.im.ai.handler.AutoReplyHandler;
import com.im.ai.handler.RagParseHandler;
import com.im.ai.handler.RagQueryHandler;
import com.im.ai.handler.SummaryHandler;
import org.springframework.stereotype.Component;

import java.util.Map;

@Component
public class TaskRouter {

    private final SummaryHandler summaryHandler;
    private final AutoReplyHandler autoReplyHandler;
    private final RagParseHandler ragParseHandler;
    private final RagQueryHandler ragQueryHandler;

    public TaskRouter(SummaryHandler summaryHandler,
                      AutoReplyHandler autoReplyHandler,
                      RagParseHandler ragParseHandler,
                      RagQueryHandler ragQueryHandler) {
        this.summaryHandler = summaryHandler;
        this.autoReplyHandler = autoReplyHandler;
        this.ragParseHandler = ragParseHandler;
        this.ragQueryHandler = ragQueryHandler;
    }

    public void route(Map<String, String> fields) {
        String taskType = fields.getOrDefault("taskType", "");
        switch (TaskType.fromValue(taskType)) {
            case SUMMARY -> summaryHandler.handle(fields);
            case AUTO_REPLY -> autoReplyHandler.handle(fields);
            case RAG_PARSE -> ragParseHandler.handle(fields);
            case RAG_QUERY -> ragQueryHandler.handle(fields);
        }
    }
}
