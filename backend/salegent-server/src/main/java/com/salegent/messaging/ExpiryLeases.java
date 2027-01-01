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
