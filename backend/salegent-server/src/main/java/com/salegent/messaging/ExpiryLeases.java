package com.salegent.messaging;

import com.salegent.entity.OrderRow;
import com.salegent.mapper.ExpiryMapper;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import java.util.Comparator;
import java.util.List;

/** 锁定候选和写入批次令牌在一个短事务内完成；返回之后才进行网络操作。 */
@Service
@Profile("mysql")
@RequiredArgsConstructor
public class ExpiryLeases {
    private final ExpiryMapper events;

    /** 短租约只分配数据库补偿任务。队列消费仍可抢先完成，最终归属由事务中的回执决定。 */
    @Transactional(isolation = Isolation.READ_COMMITTED)
    public List<String> acquireRecovery(int size) {
        if (size < 1 || size > 64) throw new IllegalArgumentException("补偿批量须在 1 到 64 之间");
        var ids = events.dueForRecovery(size);
        if (!ids.isEmpty() && events.leaseRecovery(ids) != ids.size())
            throw new IllegalStateException("补偿领取数量不一致");
        return ids;
    }

    @Transactional(isolation = Isolation.READ_COMMITTED)
    public List<OrderRow> acquire(int size, String token) {
        var rows = events.pending(size);
        if (!rows.isEmpty() && events.claim(rows, token) != rows.size())
            throw new IllegalStateException("到期事件领取数量不一致");
        return rows.stream().sorted(Comparator.comparingLong(OrderRow::getDeadline)).toList();
    }

    @Transactional(isolation = Isolation.READ_COMMITTED)
    public int confirm(List<OrderRow> rows, String token) {
        return events.confirmed(rows, token);
    }
}
