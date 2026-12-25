package com.salegent.messaging;

import com.salegent.mapper.ExpiryMapper;
import com.salegent.service.OrderService;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import java.time.Instant;

/** 消息只给出订单编号。重新查截止时间和归属，关单、释放库存和消费标记在同一事务提交。 */
@Service
@Profile("mysql")
@RequiredArgsConstructor
public class ExpiryProcessor {
    private final ExpiryMapper events;
    private final OrderService orders;

    @Transactional
    public boolean handle(String id) {
        var row = events.lockUnprocessed(id);
        if (row == null) return false;
        if (row.getDeadline() > Instant.now().getEpochSecond()) {
            throw new IllegalStateException("到期事件提前送达");
        }
        orders.close(row.getCustomerId(), id, true);
        events.handled(id);
        return true;
    }
}
