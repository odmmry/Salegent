package com.salegent.messaging;

import com.rabbitmq.client.AMQP;
import com.rabbitmq.client.Channel;
import com.rabbitmq.client.Delivery;
import com.rabbitmq.client.Envelope;
import com.salegent.entity.OrderRow;
import com.salegent.mapper.ExpiryMapper;
import com.salegent.service.OrderClosure;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.CannotGetJdbcConnectionException;
import org.springframework.transaction.CannotCreateTransactionException;
import org.springframework.transaction.TransactionSystemException;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.sql.SQLException;
import java.sql.SQLTransientConnectionException;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class ExpiryDeliveryTest {
    private final String id = UUID.randomUUID().toString();
    private final Channel channel = mock(Channel.class);
    private final ExpiryProcessor processor = mock(ExpiryProcessor.class);
    private final ExpiryDelivery.Pause pause = mock(ExpiryDelivery.Pause.class);
    private final ExpiryDelivery delivery = new ExpiryDelivery(channel, processor, pause);

    private Delivery message(long tag) {
        return new Delivery(new Envelope(tag, tag > 1, "", "ready"),
                new AMQP.BasicProperties.Builder().messageId(id).build(), id.getBytes(StandardCharsets.UTF_8));
    }

    @Test
    void boundedBackoffPrecedesSingleNackAndSuccessfulDeliveryResetsWait() throws Exception {
        var busy = new CannotCreateTransactionException("no connection");
        when(processor.handle(id)).thenThrow(busy).thenThrow(busy).thenThrow(busy)
                .thenThrow(busy).thenThrow(busy).thenReturn(false)
                .thenThrow(new CannotGetJdbcConnectionException("pool", new SQLTransientConnectionException()));
        for (int i = 1; i <= 7; i++) delivery.handle("", message(i));
        var calls = inOrder(pause, channel);
        long tag = 0;
        for (long ms : new long[]{250, 500, 1000, 2000, 2000}) {
            calls.verify(pause).sleep(ms);
            calls.verify(channel).basicNack(++tag, false, true);
        }
        calls.verify(channel).basicAck(6, false);
        calls.verify(pause).sleep(250);
        calls.verify(channel).basicNack(7, false, true);
        verifyNoMoreInteractions(channel, pause);
    }

    @Test
    void businessAndMalformedMessagesAreNotRequeued() throws Exception {
        when(processor.handle(id)).thenThrow(new IllegalStateException("inventory mismatch"));
        delivery.handle("", message(1));
        var malformed = new Delivery(message(2).getEnvelope(), message(2).getProperties(), new byte[0]);
        delivery.handle("", malformed);
        verify(processor, times(1)).handle(id);
        verify(channel).basicReject(1, false);
        verify(channel).basicReject(2, false);
        verifyNoMoreInteractions(channel);
        verifyNoInteractions(pause);
    }

    @Test
    void earlyDeliveryRetriesWithoutMarkingHandledOrClosingBeforeDeadline() throws Exception {
        var events = mock(ExpiryMapper.class);
        var orders = mock(OrderClosure.class);
        var row = new OrderRow();
        row.setOrderId(id);
        row.setDeadline(Long.MAX_VALUE);
        when(events.lockUnprocessed(id)).thenReturn(row);
        when(events.handled(id)).thenReturn(1);
        var worker = new ExpiryDelivery(channel, new ExpiryProcessor(events, orders), pause);
        worker.handle("", message(1));
        verifyNoInteractions(orders);
        verify(events, never()).handled(id);
        var order = inOrder(pause, channel);
        order.verify(pause).sleep(250);
        order.verify(channel).basicNack(1, false, true);
        row.setDeadline(0L);
        worker.handle("", message(2));
        verify(orders).closeLocked(row, true);
        verify(events).handled(id);
        order.verify(channel).basicAck(2, false);
        verifyNoMoreInteractions(channel);
    }

    @Test
    void onlyConnectionOrTransientLockFailuresQualify() {
        assertTrue(ExpiryDelivery.temporaryDatabaseFailure(
                new TransactionSystemException("commit", new SQLException("disconnect", "08S01"))));
        var rollback = new TransactionSystemException("rollback", new SQLException("closed"));
        rollback.initApplicationException(new RuntimeException(new SQLException("connection lost", "08003")));
        assertTrue(ExpiryDelivery.temporaryDatabaseFailure(rollback));
        assertTrue(ExpiryDelivery.temporaryDatabaseFailure(new SQLException("locked", "HY000", 1205)));
        assertFalse(ExpiryDelivery.temporaryDatabaseFailure(new SQLException("bad input", "23000")));
        assertFalse(ExpiryDelivery.temporaryDatabaseFailure(new CannotCreateTransactionException(
                "credentials", new SQLException("access denied", "28000"))));
        assertFalse(ExpiryDelivery.temporaryDatabaseFailure(new RuntimeException(new SQLException("trigger", "45000"))));
    }

    @Test
    void onlyFencingErrorsMayRequeueDuringPromotion() {
        assertTrue(ExpiryDelivery.temporaryDatabaseFailure(
                new SQLException("server is running with the --read-only option", "HY000", 1290)));
        assertFalse(ExpiryDelivery.temporaryDatabaseFailure(
                new SQLException("server is running with the --secure-file-priv option", "HY000", 1290)));
    }

    @Test
    void lostAckAndRedeliveryOnNewChannelDoNotCloseAgain() throws Exception {
        var outbox = mock(ExpiryMapper.class);
        var orders = mock(OrderClosure.class);
        var handler = new ExpiryProcessor(outbox, orders);
        var row = new OrderRow();
        row.setOrderId(id);
        row.setDeadline(0L);
        when(outbox.lockUnprocessed(id)).thenReturn(row).thenReturn(null);
        when(outbox.handled(id)).thenReturn(1);
        when(channel.isOpen()).thenReturn(true);
        doThrow(new IOException("lost ack")).when(channel).basicAck(1, false);
        var original = new ExpiryDelivery(channel, handler, pause);
        assertThrows(IOException.class, () -> original.handle("", message(1)));
        verify(channel).abort();
        verify(channel, never()).basicReject(anyLong(), anyBoolean());
        verify(channel, never()).basicNack(anyLong(), anyBoolean(), anyBoolean());
        var replacement = mock(Channel.class);
        new ExpiryDelivery(replacement, handler, pause).handle("", message(42));
        verify(replacement).basicAck(42, false);
        verify(orders, times(1)).closeLocked(row, true);
        verify(outbox, times(1)).handled(id);
    }
}
