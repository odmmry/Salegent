package com.salegent.messaging;

import com.salegent.mapper.ExpiryMapper;
import com.salegent.service.OrderClosure;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import java.time.Instant;

/** 消息只给出订单编号。先锁事件，再与支付共用订单行锁。关单、释放库存和消费标记在同一事务提交。 */
@Service
@Profile("mysql")
@RequiredArgsConstructor
public class ExpiryProcessor {
    private final ExpiryMapper events;
    private final OrderClosure closure;

    static final class NotDueYet extends IllegalStateException {
        NotDueYet() { super("到期事件提前送达"); }
    }

    @Transactional
    public boolean handle(String id) {
        var row = events.lockUnprocessed(id);
        if (row == null) return false;
        if (row.getDeadline() > Instant.now().getEpochSecond()) {
            throw new NotDueYet();
        }
        closure.closeLocked(row, true);
        if (events.handled(id) != 1) throw new IllegalStateException("到期事件回执写入失败");
        return true;
    }
}
