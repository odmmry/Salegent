package com.salegent.messaging;

import com.salegent.mapper.ExpiryMapper;
import com.salegent.service.OrderClosure;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.TreeMap;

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

    /** 同一通道的订单按 SKU 汇总。超大批、提前或异常消息交还单条路径。 */
    @Transactional
    public Set<String> handleBatch(List<String> ids) {
        var rows = events.lockBatch(ids);
        if (rows.isEmpty()) return Set.of();
        long now = Instant.now().getEpochSecond();
        var receipts = new ArrayList<String>();
        var pending = new ArrayList<String>();
        var units = new TreeMap<String, Integer>();
        for (var row : rows) {
            if (row.getDeadline() > now) throw new NotDueYet();
            receipts.add(row.getOrderId());
            if (!"PENDING_PAYMENT".equals(row.getStatus())) continue;
            for (var line : closure.readItems(row)) {
                if (line.quantity() <= 0) throw new IllegalStateException("预占件数异常");
                units.merge(line.skuId(), line.quantity(), Math::addExact);
                if (units.size() > 64) throw new IllegalStateException("大购物车独立处理");
            }
            pending.add(row.getOrderId());
        }
        if (!pending.isEmpty() && events.closeDue(pending, now) != pending.size())
            throw new IllegalStateException("到期订单状态变化");
        if (events.handleBatch(receipts) != receipts.size())
            throw new IllegalStateException("到期事件回执写入失败");
        // 热点库存最后写入。只要有一个 SKU 的预占不足，订单、回执、库存一起回滚。
        var releases = units.entrySet().stream()
                .map(e -> new ExpiryMapper.Release(e.getKey(), e.getValue())).toList();
        if (!releases.isEmpty() && events.releaseBatch(releases) != releases.size())
            throw new IllegalStateException("预占释放数量异常");
        return Set.copyOf(receipts);
    }
}
