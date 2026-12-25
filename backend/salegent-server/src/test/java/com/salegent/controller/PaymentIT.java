package com.salegent.controller;

import com.salegent.dto.CustomerLoginDTO;
import com.salegent.dto.PaymentDTO;
import com.salegent.client.GatewayClient;
import com.salegent.mapper.PaymentMapper;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import static org.mockito.Mockito.*;
import com.salegent.service.*;
import com.salegent.vo.OrderVO;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;
import java.util.UUID;

import static com.salegent.dto.PaymentDTO.Scenario.*;
import static org.junit.jupiter.api.Assertions.*;

/** 测试事务内手动触发结算和核实，避免依赖定时任务的执行顺序。 */
@SpringBootTest
@Transactional(isolation = Isolation.READ_COMMITTED)
class PaymentIT {
    @Autowired CustomerService customers;
    @Autowired CartService cart;
    @Autowired OrderService orders;
    @Autowired PaymentService payments;
    @MockitoBean GatewayClient bank;
    @Autowired PaymentMapper attempts;

    private void result(String id, String status) {
        var payment = new com.salegent.entity.Payment();
        org.springframework.beans.BeanUtils.copyProperties(attempts.lookup(id), payment);
        payment.setStatus(status);
        if ("SUCCESS".equals(status)) payment.setTransactionId(UUID.randomUUID().toString());
        when(bank.query(id)).thenReturn(payment);
    }
    @Autowired JdbcTemplate jdbc;
    private long buyer;

    private String prepare() {
        var form = new CustomerLoginDTO();
        form.setUsername("pay_" + UUID.randomUUID().toString().substring(0, 8));
        form.setPassword("payment-test-only");
        buyer = customers.register(form).id();
        cart.add(buyer, "SP-AIR13-1");
        return orders.confirm(buyer, orders.preview(buyer).proposalId()).orderId();
    }

    private OrderVO current() {
        return orders.history(buyer).get(0);
    }

    private int reserved() {
        return jdbc.queryForObject("SELECT reserved FROM inventory WHERE sku_id='SP-AIR13-1'", Integer.class);
    }

    @Test
    void replayAndDuplicateDelivery() throws Exception {
        String id = prepare();
        int before = reserved();
        var request = new PaymentDTO(UUID.randomUUID(), DUPLICATE);
        String payment = payments.submit(buyer, id, request);
        assertEquals(payment, payments.submit(buyer, id, request));
        assertEquals("PAYMENT_VERIFYING", current().status());
        assertThrows(ResponseStatusException.class, () -> orders.close(buyer, id, false));
        assertThrows(ResponseStatusException.class, () -> payments.submit(buyer,id,new PaymentDTO(UUID.randomUUID(), SUCCESS)));
        result(payment, "SUCCESS");
        payments.reconcile(payment);
        payments.reconcile(payment);
        assertEquals("PAID", current().status());
        assertEquals(bank.query(payment).getTransactionId(), current().transactionId());
        assertNotNull(current().transactionId());
        assertEquals(before, reserved());
        assertEquals(payment, payments.submit(buyer, id, request));
        assertThrows(ResponseStatusException.class, () -> orders.close(buyer, id, false));
    }

    @Test
    void refusalAllowsRetry() throws Exception {
        String id = prepare();
        String payment = payments.submit(buyer,id,new PaymentDTO(UUID.randomUUID(), DECLINE));
        result(payment, "FAILED");
        payments.reconcile(payment);
        assertEquals("PENDING_PAYMENT", current().status());
        assertTrue(current().hadFailure());
        assertNotEquals(payment, payments.submit(buyer,id,new PaymentDTO(UUID.randomUUID(), DELAYED)));
        assertEquals("PAYMENT_VERIFYING", current().status());
    }

    @Test
    void recoverWhenResponseLost() {
        String id = prepare();
        String payment = payments.submit(buyer, id, new PaymentDTO(UUID.randomUUID(), DROP_RESPONSE));
        when(bank.submit(any())).thenThrow(new IllegalStateException("连接中断"));
        assertThrows(IllegalStateException.class, () -> payments.reconcile(payment));
        assertEquals("PAYMENT_VERIFYING", current().status());
        result(payment, "SUCCESS");
        payments.reconcile(payment);
        verify(bank, times(1)).submit(any());
        assertEquals("PAID", current().status());
    }

    @Test
    void cancellationWins() {
        String id = prepare();
        int before = reserved();
        orders.close(buyer, id, false);
        assertThrows(ResponseStatusException.class, () -> payments.submit(buyer,id,new PaymentDTO(UUID.randomUUID(), SUCCESS)));
        assertEquals(before - 1, reserved());
        assertEquals("CLOSED", current().status());
    }
}
