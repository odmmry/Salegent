package com.salegent.controller;

import com.salegent.service.*;
import com.salegent.dto.CustomerLoginDTO;
import com.salegent.vo.OrderVO;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;

import static org.junit.jupiter.api.Assertions.*;

/** 使用事务回滚测试商品、账号和订单数据。 */
@SpringBootTest
@Transactional(isolation = Isolation.READ_COMMITTED)
class OrderIT {
    @Autowired CustomerService customers;
    @Autowired CartService cart;
    @Autowired OrderService orders;
    @Autowired JdbcTemplate jdbc;

    private long buyer(String name) {
        CustomerLoginDTO form = new CustomerLoginDTO();
        form.setUsername(name);
        form.setPassword("order-test-only");
        return customers.register(form).id();
    }

    private int reserved() {
        return jdbc.queryForObject("SELECT reserved FROM inventory WHERE sku_id='SP-AIR13-1'", Integer.class);
    }

    @Test
    void lookupDoesNotConfirmAndDoesNotLeakAnotherCustomersSnapshot() {
        long owner = buyer("lookup_owner");
        long other = buyer("lookup_other");
        cart.add(owner, "SP-AIR13-1");
        int before = reserved();
        OrderVO draft = orders.preview(owner);
        String id = draft.proposalId();
        assertEquals(draft, orders.lookup(owner, id));
        assertEquals(404, assertThrows(ResponseStatusException.class, () -> orders.lookup(other, id))
                .getStatusCode().value());
        assertEquals(404, assertThrows(ResponseStatusException.class, () -> orders.discard(other, id))
                .getStatusCode().value());
        assertEquals(1, cart.list(owner).count());
        assertEquals(before, reserved());
        assertTrue(orders.history(owner).isEmpty());
        orders.discard(owner, id);
        assertEquals(404, assertThrows(ResponseStatusException.class, () -> orders.confirm(owner, id))
                .getStatusCode().value());
        assertEquals(1, cart.list(owner).count());
        assertEquals(before, reserved());
    }

    @Test
    void discardCannotCancelAnOrderAndLookupTracksItsStatus() {
        long owner = buyer("lookup_confirmed");
        cart.add(owner, "SP-AIR13-1");
        int before = reserved();
        String id = orders.preview(owner).proposalId();
        OrderVO order = orders.confirm(owner, id);
        assertEquals(order, orders.lookup(owner, id));
        assertEquals(409, assertThrows(ResponseStatusException.class, () -> orders.discard(owner, id))
                .getStatusCode().value());
        assertEquals(before + 1, reserved());
        OrderVO closed = orders.close(owner, order.orderId(), false);
        assertEquals(closed, orders.lookup(owner, id));
        assertEquals(before, reserved());
    }

    @Test
    void confirmAndCancelOnce() {
        long owner = buyer("order_test_a");
        cart.add(owner,"SP-AIR13-1");
        int before = reserved();
        OrderVO draft = orders.preview(owner);
        assertEquals(before, reserved());
        OrderVO order = orders.confirm(owner, draft.proposalId());
        assertEquals(order, orders.confirm(owner, draft.proposalId()));
        assertEquals(0, cart.list(owner).count());
        assertEquals(before + 1, reserved());
        assertEquals(order, orders.close(owner, order.orderId(), true));
        OrderVO closed = orders.close(owner, order.orderId(), false);
        assertEquals("CLOSED", closed.status());
        assertEquals(closed, orders.close(owner, order.orderId(), false));
        assertEquals(closed, orders.confirm(owner, draft.proposalId()));
        assertEquals(before, reserved());
    }

    @Test
    void soldOutSecondLineDoesNotReserveTheFirstOrRemoveCartItems() {
        long owner = buyer("bundle_shortage");
        cart.add(owner, "SP-AIR13-2");
        cart.add(owner, "SP-AIR13-1");
        OrderVO draft = orders.preview(owner);
        assertEquals(2, draft.items().size());
        int before = reserved();
        jdbc.update("UPDATE inventory SET on_hand=reserved WHERE sku_id='SP-AIR13-2'");
        session.clearCache();
        var failure = assertThrows(ResponseStatusException.class, () -> orders.confirm(owner, draft.proposalId()));
        assertEquals(409, failure.getStatusCode().value());
        assertEquals("库存不足，请重新结算", failure.getReason());
        assertEquals(before, reserved());
        assertEquals(2, cart.list(owner).count());
        assertTrue(orders.history(owner).isEmpty());
    }

    @Test
    void expiredDraftCannotReserveButAnExpiredReceiptStillReturnsItsOrder() {
        long owner = buyer("expired_receipt");
        cart.add(owner, "SP-AIR13-1");
        int before = reserved();
        String stale = orders.preview(owner).proposalId();
        String used = orders.preview(owner).proposalId();
        var order = orders.confirm(owner, used);
        jdbc.update("UPDATE checkout_proposal SET expires_at=0 WHERE customer_id=?", owner);
        session.clearCache();
        var replay = orders.confirm(owner, used);
        assertEquals(0L, replay.expiresAt());
        assertEquals(order.orderId(), replay.orderId());
        assertEquals(order.status(), replay.status());
        assertEquals(order.items(), replay.items());
        var failure = assertThrows(ResponseStatusException.class, () -> orders.confirm(owner, stale));
        assertEquals(409, failure.getStatusCode().value());
        assertEquals("确认单已过期，请重新结算", failure.getReason());
        assertEquals(before + 1, reserved());
        assertEquals(1, orders.history(owner).size());
    }

    @Test
    void rejectChangedPriceAndOtherCustomer() {
        long owner = buyer("order_test_b");
        long other = buyer("order_test_c");
        cart.add(owner,"SP-AIR13-1");
        OrderVO draft = orders.preview(owner);
        assertTrue(orders.history(other).isEmpty());
        assertThrows(ResponseStatusException.class, () -> orders.confirm(other, draft.proposalId()));
        jdbc.update("UPDATE sku_price SET price_fen=price_fen+1 WHERE sku_id='SP-AIR13-1'");
        // 清除本测试事务内的 MyBatis 缓存，模拟下一次 HTTP 请求。
        session.clearCache();
        assertThrows(ResponseStatusException.class, () -> orders.confirm(owner, draft.proposalId()));
        assertEquals(1, cart.list(owner).count());
        assertTrue(orders.history(owner).isEmpty());
    }

    @Autowired org.apache.ibatis.session.SqlSession session;
}
