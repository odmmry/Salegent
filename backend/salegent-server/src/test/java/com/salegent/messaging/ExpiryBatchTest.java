package com.salegent.messaging;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.rabbitmq.client.AMQP;
import com.rabbitmq.client.Channel;
import com.rabbitmq.client.Delivery;
import com.rabbitmq.client.Envelope;
import com.salegent.entity.OrderRow;
import com.salegent.mapper.ExpiryMapper;
import com.salegent.mapper.ExpiryMapper.Release;
import com.salegent.mapper.OrderMapper;
import com.salegent.service.OrderClosure;
import com.salegent.vo.OrderVO.Line;
import org.apache.ibatis.session.Configuration;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class ExpiryBatchTest {
    private final ExpiryMapper events = mock(ExpiryMapper.class);
    private final ObjectMapper json = new ObjectMapper();
    private final ExpiryProcessor processor = new ExpiryProcessor(events, new OrderClosure(mock(OrderMapper.class), json));
    private final String a = UUID.randomUUID().toString(), b = UUID.randomUUID().toString();
    private final List<String> ids = List.of(a,b).stream().sorted().toList();

    private OrderRow row(String id, String status, Line... lines) throws IOException {
        var row = new OrderRow();
        row.setOrderId(id);
        row.setStatus(status);
        row.setDeadline(1L);
        if ("PENDING_PAYMENT".equals(status)) row.setItems(json.writeValueAsString(lines));
        return row;
    }

    private Line line(String sku, int quantity) {
        return new Line(sku, "test", "", "", quantity, 123);
    }

    @Test
    void aggregatesSharedSkuInStableOrderAndRejectsPartialRelease() throws Exception {
        var first = row(a, "PENDING_PAYMENT", line("X", 2), line("Y", 1));
        var second = row(b, "PENDING_PAYMENT", line("X", 1));
        when(events.lockBatch(ids)).thenReturn(List.of(first, second));
        when(events.closeDue(eq(List.of(a, b)), anyLong())).thenReturn(2);
        when(events.handleBatch(List.of(a, b))).thenReturn(2);
        var release = List.of(new Release("X", 3), new Release("Y", 1));
        when(events.releaseBatch(release)).thenReturn(2, 1);
        assertEquals(Set.of(a, b), processor.handleBatch(ids));
        assertThrows(IllegalStateException.class, () -> processor.handleBatch(ids));
        verify(events, times(2)).releaseBatch(release);
    }

    @Test
    void neverReleasesVerifyingOrPaidOrders() throws Exception {
        when(events.lockBatch(ids)).thenReturn(List.of(row(a, "PAYMENT_VERIFYING"), row(b, "PAID")));
        when(events.handleBatch(List.of(a, b))).thenReturn(2, 1);
        assertEquals(Set.of(a, b), processor.handleBatch(ids));
        assertThrows(IllegalStateException.class, () -> processor.handleBatch(ids));
        verify(events, never()).closeDue(anyList(), anyLong());
        verify(events, never()).releaseBatch(anyList());
    }

    @Test
    void earlyDeliveryAbortsBeforeAnyMutation() throws Exception {
        var early = row(b, "PENDING_PAYMENT", line("X", 1));
        early.setDeadline(Long.MAX_VALUE);
        when(events.lockBatch(ids)).thenReturn(List.of(row(a, "PENDING_PAYMENT", line("X", 1)), early));
        assertThrows(ExpiryProcessor.NotDueYet.class, () -> processor.handleBatch(ids));
        verify(events).lockBatch(ids);
        verifyNoMoreInteractions(events);
    }

    private Delivery msg(String id, long tag) {
        return new Delivery(new Envelope(tag, false, "", "ready"),
                new AMQP.BasicProperties.Builder().messageId(id).build(), id.getBytes(StandardCharsets.UTF_8));
    }

    @Test
    void duplicateTagsShareOneCommitAndAckFailureNeverRunsBusinessFallback() throws Exception {
        var handler = mock(ExpiryProcessor.class);
        var channel = mock(Channel.class);
        var delivery = new ExpiryDelivery(channel, handler, millis -> fail());
        when(handler.handleBatch(ids)).thenReturn(Set.of(a,b));
        doThrow(new IOException("closed")).when(channel).basicAck(3, false);
        assertThrows(IOException.class, () -> delivery.batch(List.of(msg(a,1), msg(b,2), msg(a,3))));
        var calls = inOrder(handler, channel);
        calls.verify(handler).handleBatch(ids);
        calls.verify(channel).basicAck(1, false);
        calls.verify(channel).basicAck(2, false);
        calls.verify(channel).basicAck(3, false);
        verify(handler, never()).handle(any());
    }

    @Test
    void failedBatchSeparatesEarlyAndPoisonMessagesFromGoodOnes() throws Exception {
        var handler = mock(ExpiryProcessor.class);
        var channel = mock(Channel.class);
        var pause = mock(ExpiryDelivery.Pause.class);
        var delivery = new ExpiryDelivery(channel, handler, pause);
        String c = UUID.randomUUID().toString();
        when(handler.handleBatch(anyList())).thenThrow(new ExpiryProcessor.NotDueYet());
        when(handler.handle(a)).thenThrow(new ExpiryProcessor.NotDueYet());
        when(handler.handle(b)).thenThrow(new IllegalStateException());
        when(handler.handle(c)).thenReturn(true);
        delivery.batch(List.of(msg(a,1), msg(b,2), msg(c,3)));
        verify(pause).sleep(250);
        verify(channel).basicNack(1, false, true);
        verify(channel).basicReject(2, false);
        verify(channel).basicAck(3, false);
    }

    @Test
    void mybatisBindsBatchValuesRatherThanConcatenatingThem() {
        var config = new Configuration();
        config.addMapper(ExpiryMapper.class);
        var args = Map.of("ids", ids, "items", List.of(new Release("x", 2), new Release("y", 1)), "now", 1L);
        Map.of("lockBatch", 2, "closeDue", 3, "handleBatch", 2, "releaseBatch", 10).forEach((name, size) -> {
            var bound = config.getMappedStatement(ExpiryMapper.class.getName() + "." + name).getBoundSql(args);
            assertEquals(size.intValue(), bound.getParameterMappings().size());
        });
    }
}
