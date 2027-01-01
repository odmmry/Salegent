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
        return ExpiryBroker.publishBatch(events, channel, returned, "delay", "ready");
    }

    @Test
    void waitOnceAndMarkOnlyOwnedClaims() throws Exception {
        when(events.pending()).thenReturn(List.of(row("due", 0), row("later", 4102444800L), row("taken", 1)));
        when(events.claim(anyString(), anyString())).thenReturn(1, 1, 0);
        assertFalse(publish());
        var order = inOrder(channel, events);
        order.verify(channel).basicPublish(eq(""), eq("ready"), eq(true), any(AMQP.BasicProperties.class), any());
        order.verify(channel).basicPublish(eq(""), eq("delay"), eq(true), any(AMQP.BasicProperties.class), any());
        order.verify(channel).waitForConfirmsOrDie(3000);
        order.verify(events).confirmed(eq("due"), anyString(), eq(0L));
        order.verify(events).confirmed(eq("later"), anyString(), eq(4102444800L));
        verify(events, never()).confirmed(eq("taken"), anyString(), anyLong());
        verify(channel, times(1)).waitForConfirmsOrDie(3000);
    }

    @Test
    void returnedOrUnconfirmedBatchMustRemainRetryable() throws Exception {
        when(events.pending()).thenReturn(List.of(row("a", 1), row("b", 1)));
        when(events.claim(anyString(), anyString())).thenReturn(1);
        doAnswer(invocation -> { returned.set(true); return null; })
            .doThrow(new TimeoutException()).when(channel).waitForConfirmsOrDie(3000);
        assertThrows(IOException.class, this::publish);
        assertThrows(TimeoutException.class, this::publish);
        verify(events, never()).confirmed(anyString(), anyString(), anyLong());
    }
}
