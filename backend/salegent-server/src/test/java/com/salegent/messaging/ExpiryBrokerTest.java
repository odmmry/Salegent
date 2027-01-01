package com.salegent.messaging;

import com.rabbitmq.client.AMQP;
import com.rabbitmq.client.Channel;
import com.salegent.entity.OrderRow;
import com.salegent.mapper.ExpiryMapper;
import org.junit.jupiter.api.Test;
import java.io.IOException;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class ExpiryBrokerTest {
    private final Channel channel = mock(Channel.class);
    private final ExpiryMapper events = mock(ExpiryMapper.class);
    private final ExpiryLeases leases = new ExpiryLeases(events);
    private final AtomicBoolean returned = new AtomicBoolean();

    @Test
    void classicAndReplicatedQueuesCannotCollide() {
        var classic = ExpiryTopology.from("rabbit", 5672, "", "shop", false);
        assertEquals("shop.expiry.", classic.name());
        assertEquals("rabbit", classic.addresses().getFirst().getHost());
        assertEquals(Map.of(), classic.arguments(null));
        assertFalse(classic.arguments("ready").containsKey("x-queue-type"));
        var quorum = ExpiryTopology.from("unused", 0, "a:5672, b:5673,c:5674", "shop", true);
        assertNotEquals(classic.name(), quorum.name());
        assertEquals(3, quorum.addresses().size());
        assertEquals(5673, quorum.addresses().get(1).getPort());
        assertEquals("quorum", quorum.arguments(null).get("x-queue-type"));
        assertEquals("at-least-once", quorum.arguments("ready").get("x-dead-letter-strategy"));
        assertEquals("reject-publish", quorum.arguments("ready").get("x-overflow"));
        assertThrows(IllegalArgumentException.class, () -> ExpiryTopology.from("", 0, "a:0", "shop", true));
    }

    private OrderRow row(String id, long deadline) {
        var order = new OrderRow();
        order.setOrderId(id);
        order.setDeadline(deadline);
        return order;
    }

    private boolean publish() throws Exception {
        return ExpiryBroker.publishBatch(leases, channel, returned, "delay", "ready", 2);
    }

    @Test
    void realMapperBindsEveryIdAndItsOwnDeadline() {
        var config = new org.apache.ibatis.session.Configuration();
        config.addMapper(ExpiryMapper.class);
        var params = Map.of("token", "test-batch", "rows", List.of(row("a", 1), row("b", 2)));
        var claim = config.getMappedStatement(ExpiryMapper.class.getName()+".claim").getBoundSql(params);
        var confirm = config.getMappedStatement(ExpiryMapper.class.getName()+".confirmed").getBoundSql(params);
        assertEquals(3, claim.getParameterMappings().size());
        assertEquals(7, confirm.getParameterMappings().size());
        assertTrue(confirm.getSql().contains("WHERE claim=? AND order_id IN"));
    }

    @Test
    void earlyAndDuplicateDeliveriesDoNotCloseOrders() {
        var orders = mock(com.salegent.service.OrderClosure.class);
        var processor = new ExpiryProcessor(events, orders);
        when(events.lockUnprocessed("later")).thenReturn(row("later", 4102444800L));
        assertThrows(IllegalStateException.class, () -> processor.handle("later"));
        assertFalse(processor.handle("done"));
        verifyNoInteractions(orders);
        verify(events, never()).handled(anyString());
    }

    @Test
    void waitOnceAndMarkOnlyOwnedClaims() throws Exception {
        var due = row("due", 0);
        var later = row("later", 4102444800L);
        when(events.pending(2)).thenReturn(List.of(later, due));
        when(events.claim(anyList(), anyString())).thenReturn(2);
        when(events.confirmed(anyList(), anyString())).thenReturn(2);
        assertTrue(publish()); // 满批立即重调度
        var order = inOrder(channel, events);
        var token = org.mockito.ArgumentCaptor.forClass(String.class);
        order.verify(events).claim(eq(List.of(later, due)), token.capture());
        order.verify(channel).basicPublish(eq(""), eq("ready"), eq(true), any(AMQP.BasicProperties.class), any());
        order.verify(channel).basicPublish(eq(""), eq("delay"), eq(true), any(AMQP.BasicProperties.class), any());
        order.verify(channel).waitForConfirmsOrDie(3000);
        order.verify(events).confirmed(eq(List.of(due, later)), eq(token.getValue()));
        verify(channel, times(1)).waitForConfirmsOrDie(3000);
        verify(events, times(1)).confirmed(anyList(), anyString());
    }

    @Test
    void emptyOrInconsistentClaimDoesNotPublish() throws Exception {
        when(events.pending(2)).thenReturn(List.of()).thenReturn(List.of(row("due", 0)));
        assertFalse(publish());
        verify(events, never()).claim(anyList(), anyString());
        assertThrows(IllegalStateException.class, this::publish);
        verifyNoInteractions(channel);
        verify(events, never()).confirmed(anyList(), anyString());
    }

    @Test
    void partialBatchAndLostLeaseNeverForceAnUnconditionalWrite() throws Exception {
        var rows = List.of(row("one", 0));
        when(events.pending(2)).thenReturn(rows);
        when(events.claim(eq(rows), anyString())).thenReturn(1);
        when(events.confirmed(eq(rows), anyString())).thenReturn(0);
        assertFalse(publish());
        verify(events).confirmed(eq(rows), anyString());
    }

    @Test
    void returnedOrUnconfirmedBatchMustRemainRetryable() throws Exception {
        when(events.pending(2)).thenReturn(List.of(row("a", 1), row("b", 1)));
        when(events.claim(anyList(), anyString())).thenReturn(2);
        doAnswer(invocation -> { returned.set(true); return null; })
            .doThrow(new TimeoutException()).when(channel).waitForConfirmsOrDie(3000);
        assertThrows(IOException.class, this::publish);
        assertThrows(TimeoutException.class, this::publish);
        verify(events, never()).confirmed(anyList(), anyString());
    }
}
