package com.salegent.messaging;

import com.salegent.mapper.ExpiryMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** 发布成功但未收到消费回执时，由在线实例核对。与消息消费共用同一提交边界。 */
@Component
@Profile("mysql")
@ConditionalOnProperty(name = "salegent.rabbit.enabled", havingValue = "true")
@RequiredArgsConstructor
@Slf4j
public class ExpiryRecovery {
    private final ExpiryMapper events;
    private final ExpiryProcessor processor;

    @Scheduled(fixedDelay = 2000)
    public void reconcile() {
        for (String id : events.overdueReceipts()) {
            try {
                // 单条自动提交，崩溃后 30 秒可再领。迟到的 MQ 消息无须等待租期。
                if (events.claimRecovery(id) != 0 && processor.handle(id))
                    log.info("expiry_queue recovered");
            } catch (RuntimeException ex) {
                log.error("expiry_queue recovery_failed {}", id, ex);
            }
        }
    }
}
