package com.salegent.messaging;

import com.salegent.mapper.ExpiryMapper;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/** 优先由队列处理。超过截止时间五秒仍无回执，在线实例独立接管，不占用支付核查调度线程。 */
@Component
@Profile("mysql")
@ConditionalOnProperty(name = "salegent.rabbit.enabled", havingValue = "true")
@Slf4j
public class ExpiryRecovery {
    private final ExpiryMapper events;
    private final ExpiryProcessor processor;
    private final ExpiryLeases leases;
    private final boolean batch;
    private final int size;
    private final java.util.concurrent.ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor(
            r -> Thread.ofPlatform().daemon().name("salegent-expiry-recovery").unstarted(r));

    public ExpiryRecovery(ExpiryMapper events, ExpiryProcessor processor, ExpiryLeases leases,
                          @Value("${salegent.rabbit.batch-recovery:true}") boolean batch,
                          @Value("${salegent.rabbit.recovery-size:32}") int size) {
        if (size < 1 || size > 64) throw new IllegalArgumentException("补偿批量须在 1 到 64 之间");
        this.events = events;
        this.processor = processor;
        this.leases = leases;
        this.batch = batch;
        this.size = size;
    }

    @PostConstruct
    void start() {
        worker.scheduleWithFixedDelay(this::reconcile, 0, batch ? 200 : 2000, TimeUnit.MILLISECONDS);
    }

    @PreDestroy
    void stop() {
        worker.shutdownNow();
    }

    void reconcile() {
        try {
            if (!batch) {
                legacy();
                return;
            }
            // 单实例同一时刻只占一条连接，每轮最多四批。失败时让出连接，不在故障期间逐单重连。
            for (int i = 0; i < 4 && !worker.isShutdown(); i++) {
                var ids = leases.acquireRecovery(size);
                if (ids.isEmpty()) return;
                if (!recover(ids) || ids.size() < size) return;
            }
        } catch (RuntimeException ex) {
            log.warn("expiry_queue recovery_retry ({})", ex.getClass().getSimpleName(), ex);
        }
    }

    private boolean recover(List<String> ids) {
        try {
            var handled = processor.handleBatch(ids);
            for (String ignored : handled) log.info("expiry_queue recovered batch_size={}", ids.size());
            return true;
        } catch (RuntimeException failure) {
            if (ExpiryDelivery.temporaryDatabaseFailure(failure)) throw failure;
            log.warn("expiry_queue recovery_fallback ({})", failure.getClass().getSimpleName());
        }
        // 事务已经结束。逐单重读回执，坏事件单独冷却，未消费的健康订单可以先完成。
        for (String id : ids) {
            if (worker.isShutdown()) break;
            try {
                if (processor.handle(id)) log.info("expiry_queue recovered batch_size=1");
            } catch (RuntimeException failure) {
                if (ExpiryDelivery.temporaryDatabaseFailure(failure)) throw failure;
                if (events.deferRecovery(id) == 1)
                    log.error("expiry_queue recovery_failed {}", id, failure);
            }
        }
        return false;
    }

    private void legacy() {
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
