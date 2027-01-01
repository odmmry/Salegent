package com.salegent.messaging;

import com.rabbitmq.client.AMQP;
import com.rabbitmq.client.Channel;
import com.rabbitmq.client.Delivery;
import com.rabbitmq.client.Envelope;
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
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

/** 仅在独立的空事件库运行。跨事务用例自行清理，其余数据随测试回滚。 */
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
    @Autowired PlatformTransactionManager transactions;

    private String order(long owner, long deadline) {
        return order(owner, deadline, "SP-AIR13-1");
    }

    private String order(long owner, long deadline, String... skus) {
        for (String sku : skus) carts.add(owner, sku);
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

    @Test
    void sharedInventoryBatchIsIdempotentAndSkipsPaymentsInFlight() {
        var user = new CustomerLoginDTO();
        user.setUsername("lease_batch");
        user.setPassword("lease-test-only");
        long owner = customers.register(user).id();
        int before = reserved();
        jdbc.update("UPDATE inventory SET on_hand=reserved+10 WHERE sku_id='SP-AIR13-1'");
        String a = order(owner, 1), b = order(owner, 1), verifying = order(owner, 1);
        jdbc.update("UPDATE sale_order SET status='PAYMENT_VERIFYING' WHERE order_id=?", verifying);
        session.clearCache();
        var ids = java.util.List.of(b, a, verifying, b);
        assertEquals(java.util.Set.of(a, b, verifying), processor.handleBatch(ids));
        assertTrue(processor.handleBatch(ids).isEmpty());
        assertFalse(processor.handle(a));
        assertEquals(before + 1, reserved());
        assertEquals("PAYMENT_VERIFYING", jdbc.queryForObject(
                "SELECT status FROM sale_order WHERE order_id=?", String.class, verifying));
        assertEquals(2, jdbc.queryForObject("""
                SELECT COUNT(*) FROM sale_order WHERE order_id IN (?,?) AND status='CLOSED' AND close_reason='TIMEOUT'
                """, Integer.class, a, b));
    }

    private static final String A = "SP-AIR13-1", B = "SP-AIR13-2";

    @FunctionalInterface
    private interface BatchCheck {
        void run(long owner, String a, String b) throws IOException;
    }

    // 不包裹测试事务。真实提交两张订单，消费返回后用独立 JDBC 读验证结果。
    private void withCommittedOrders(BatchCheck check) throws IOException {
        assertFalse(TransactionSynchronizationManager.isActualTransactionActive());
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM sale_order", Integer.class),
                "跨事务测试只能使用独立空订单库");
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM expiry_outbox", Integer.class));
        var initial = jdbc.query("SELECT sku_id,on_hand,reserved FROM inventory WHERE sku_id IN (?,?)",
                (rs, n) -> new Stock(rs.getString(1), rs.getInt(2), rs.getInt(3)), A, B);
        assertEquals(2, initial.size());
        var user = new CustomerLoginDTO();
        user.setUsername("batch_" + UUID.randomUUID().toString().substring(0, 8));
        user.setPassword("lease-test-only");
        long owner = customers.register(user).id();
        try {
            jdbc.update("UPDATE inventory SET on_hand=10,reserved=0 WHERE sku_id IN (?,?)", A, B);
            String a = order(owner, 1, A), b = order(owner, 1, B);
            assertReserved(1, 1);
            check.run(owner, a, b);
        } finally {
            new TransactionTemplate(transactions).executeWithoutResult(status -> {
                jdbc.update("""
                        DELETE e FROM expiry_outbox e JOIN sale_order o ON e.order_id=o.order_id
                        JOIN checkout_proposal p ON p.proposal_id=o.proposal_id WHERE p.customer_id=?
                        """, owner);
                jdbc.update("""
                        DELETE o FROM sale_order o JOIN checkout_proposal p ON p.proposal_id=o.proposal_id
                        WHERE p.customer_id=?
                        """, owner);
                jdbc.update("DELETE FROM checkout_proposal WHERE customer_id=?", owner);
                jdbc.update("DELETE FROM cart_item WHERE customer_id=?", owner);
                jdbc.update("DELETE FROM customer WHERE id=? AND username=?", owner, user.getUsername());
                for (var row : initial)
                    jdbc.update("UPDATE inventory SET on_hand=?,reserved=? WHERE sku_id=?",
                            row.onHand(), row.reserved(), row.sku());
            });
        }
    }

    private record Stock(String sku, int onHand, int reserved) {}

    private void assertReserved(int a, int b) {
        assertEquals(List.of(new Stock(A, 10, a), new Stock(B, 10, b)), jdbc.query(
                "SELECT sku_id,on_hand,reserved FROM inventory WHERE sku_id IN (?,?) ORDER BY sku_id",
                (rs, n) -> new Stock(rs.getString(1), rs.getInt(2), rs.getInt(3)), A, B));
    }

    private void assertOrders(boolean closed, String... ids) {
        assertFalse(TransactionSynchronizationManager.isActualTransactionActive());
        for (String id : ids) {
            var row = jdbc.queryForMap("""
                    SELECT o.status,o.close_reason,e.handled_at FROM sale_order o
                    JOIN expiry_outbox e ON e.order_id=o.order_id WHERE o.order_id=?
                    """, id);
            assertEquals(closed ? "CLOSED" : "PENDING_PAYMENT", row.get("status"), id);
            assertEquals(closed ? "TIMEOUT" : null, row.get("close_reason"), id);
            assertEquals(closed, row.get("handled_at") != null, id);
        }
    }

    @Test
    @org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable(named = "SALEGENT_DISPOSABLE_ORDER_DB", matches = "1")
    @Transactional(propagation = Propagation.NOT_SUPPORTED)
    void oneShortReservationRollsBackBothOrdersReceiptsAndHealthySku() throws IOException {
        withCommittedOrders((owner, a, b) -> {
            // A 能更新，B 预占不足。直接调用事务代理，避开投递层预期的逐单降级。
            assertEquals(1, jdbc.update("UPDATE inventory SET reserved=0 WHERE sku_id=? AND reserved=1", B));
            var ids = List.of(a, b);
            var failure = assertThrows(IllegalStateException.class, () -> processor.handleBatch(ids));
            assertEquals("预占释放数量异常", failure.getMessage());
            assertOrders(false, a, b);
            assertReserved(1, 0);

            assertEquals(1, jdbc.update("UPDATE inventory SET reserved=1 WHERE sku_id=? AND reserved=0", B));
            assertEquals(Set.of(a, b), processor.handleBatch(ids));
            assertOrders(true, a, b);
            assertReserved(0, 0);
        });
    }

    private Delivery message(String id, long tag, boolean redelivered) {
        return new Delivery(new Envelope(tag, redelivered, "", "ready"),
                new AMQP.BasicProperties.Builder().messageId(id).build(), id.getBytes(StandardCharsets.UTF_8));
    }

    @Test
    @org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable(named = "SALEGENT_DISPOSABLE_ORDER_DB", matches = "1")
    @Transactional(propagation = Propagation.NOT_SUPPORTED)
    void firstAckLostAfterCommitThenWholeBatchRedeliveredPreservesOtherReservations() throws IOException {
        withCommittedOrders((owner, a, b) -> {
            // 两个 SKU 都另有真实预占，重复释放不会被 reserved >= quantity 掩盖。
            String other = order(owner, Long.MAX_VALUE, A, B);
            assertReserved(2, 2);
            var lost = mock(Channel.class);
            var failure = new IOException("first ACK lost");
            doAnswer(call -> {
                assertOrders(true, a, b);
                assertReserved(1, 1);
                throw failure;
            }).when(lost).basicAck(1L, false);
            var first = new ExpiryDelivery(lost, processor, ms -> fail());
            assertSame(failure, assertThrows(IOException.class, () ->
                    first.batch(List.of(message(a, 1, false), message(b, 2, false)))));
            verify(lost).basicAck(1L, false);
            verifyNoMoreInteractions(lost);

            var fresh = mock(Channel.class);
            new ExpiryDelivery(fresh, processor, ms -> fail()).batch(
                    List.of(message(b, 11, true), message(a, 12, true)));
            verify(fresh).basicAck(11L, false);
            verify(fresh).basicAck(12L, false);
            verifyNoMoreInteractions(fresh);
            assertOrders(true, a, b);
            assertOrders(false, other);
            assertReserved(1, 1);
        });
    }

    private int reserved() {
        return jdbc.queryForObject("SELECT reserved FROM inventory WHERE sku_id='SP-AIR13-1'", Integer.class);
    }
}
