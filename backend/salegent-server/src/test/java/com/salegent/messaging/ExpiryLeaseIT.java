package com.salegent.messaging;

import com.salegent.dto.CustomerLoginDTO;
import com.salegent.mapper.ExpiryMapper;
import com.salegent.service.CartService;
import com.salegent.service.CustomerService;
import com.salegent.service.OrderService;
import org.apache.ibatis.session.SqlSession;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;

import java.util.UUID;
import static org.junit.jupiter.api.Assertions.*;

/** 仅在独立的空事件库运行，使用真实订单和 MySQL，所有数据随测试回滚。 */
@SpringBootTest(properties = {"salegent.rabbit.enabled=false", "salegent.order.sweep-start-ms=600000"})
@Transactional(isolation = Isolation.READ_COMMITTED)
class ExpiryLeaseIT {
    @Autowired CustomerService customers;
    @Autowired CartService carts;
    @Autowired OrderService orders;
    @Autowired ExpiryMapper events;
    @Autowired ExpiryLeases leases;
    @Autowired ExpiryProcessor processor;
    @Autowired SqlSession session;
    @Autowired JdbcTemplate jdbc;

    private String order(long owner, long deadline) {
        carts.add(owner, "SP-AIR13-1");
        var id = orders.confirm(owner, orders.preview(owner).proposalId()).orderId();
        jdbc.update("UPDATE sale_order SET deadline=? WHERE order_id=?", deadline, id);
        events.enqueue(id);
        return id;
    }

    @Test
    void staleBatchCanOnlyConfirmRemainingClaimsEvenIfConsumerFinishesFirst() {
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM expiry_outbox", Integer.class));
        var user = new CustomerLoginDTO();
        user.setUsername("lease_it");
        user.setPassword("lease-test-only");
        long owner = customers.register(user).id();
        int before = reserved();
        long future = jdbc.queryForObject("SELECT UNIX_TIMESTAMP()", Long.class) + 600;
        String later = order(owner, future), due = order(owner, 1);
        String first = UUID.randomUUID().toString(), second = UUID.randomUUID().toString();
        var batch = leases.acquire(2, first);
        assertEquals(2, batch.size());
        assertEquals(due, batch.getFirst().getOrderId());
        assertTrue(leases.acquire(2, second).isEmpty());

        jdbc.update("UPDATE expiry_outbox SET next_attempt=0 WHERE order_id=?", due);
        session.clearCache();
        var taken = leases.acquire(2, second);
        assertEquals(1, taken.size());
        assertEquals(due, taken.getFirst().getOrderId());
        assertEquals(1, leases.confirm(batch, first));
        assertEquals(future + 5, jdbc.queryForObject(
                "SELECT next_attempt FROM expiry_outbox WHERE order_id=?", Long.class, later));
        assertEquals(second, jdbc.queryForObject(
                "SELECT claim FROM expiry_outbox WHERE order_id=?", String.class, due));
        assertTrue(processor.handle(due));
        assertFalse(processor.handle(due));
        assertEquals(1, leases.confirm(taken, second));
        assertEquals(0, leases.confirm(taken, second));
        assertEquals(1, jdbc.queryForObject("""
                SELECT COUNT(*) FROM expiry_outbox WHERE order_id=? AND handled_at IS NOT NULL
                    AND published_at IS NOT NULL AND claim IS NULL AND attempts=2
                """, Integer.class, due));
        assertEquals(before + 1, reserved());
        assertTrue(events.overdueReceipts().isEmpty());
    }

    private int reserved() {
        return jdbc.queryForObject("SELECT reserved FROM inventory WHERE sku_id='SP-AIR13-1'", Integer.class);
    }
}
