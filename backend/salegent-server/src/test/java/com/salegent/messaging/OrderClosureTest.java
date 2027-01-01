package com.salegent.messaging;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.entity.OrderRow;
import com.salegent.mapper.ExpiryMapper;
import com.salegent.mapper.OrderMapper;
import com.salegent.service.OrderClosure;
import com.salegent.vo.OrderVO.Line;
import org.junit.jupiter.api.Test;
import org.springframework.web.server.ResponseStatusException;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class OrderClosureTest {
    private final OrderMapper orders = mock(OrderMapper.class);
    private final ExpiryMapper events = mock(ExpiryMapper.class);
    private final ObjectMapper json = new ObjectMapper();
    private final OrderClosure closure = new OrderClosure(orders, json);
    private final ExpiryProcessor processor = new ExpiryProcessor(events, closure);
    private final Line item = new Line("sku", "test", "", "", 2, 850);

    private OrderRow locked(String status) {
        var row = new OrderRow();
        row.setOrderId("id");
        row.setStatus(status);
        row.setDeadline(1L);
        when(events.lockUnprocessed("id")).thenReturn(row);
        when(events.handled("id")).thenReturn(1);
        return row;
    }

    @Test
    void verifyingPaidAndClosedOrdersKeepTheirStateAndReservation() {
        for (String status : List.of("PAYMENT_VERIFYING", "PAID", "CLOSED", "SHIPPED")) {
            var row = locked(status); // 无须读取快照
            assertTrue(processor.handle("id"));
            assertEquals(status, row.getStatus());
        }
        verify(events, times(4)).handled("id");
        verifyNoInteractions(orders);
    }

    @Test
    void duePendingOrderReleasesSnapshotWithoutAnotherOrderRead() throws Exception {
        var row = locked("PENDING_PAYMENT");
        row.setItems(json.writeValueAsString(List.of(item)));
        when(orders.close("id", "TIMEOUT")).thenReturn(1);
        when(orders.release(item)).thenReturn(1);
        assertTrue(processor.handle("id"));
        var calls = inOrder(events, orders);
        calls.verify(events).lockUnprocessed("id");
        calls.verify(orders).close("id", "TIMEOUT");
        calls.verify(orders).release(item);
        calls.verify(events).handled("id");
        verifyNoMoreInteractions(orders, events);
        assertEquals("CLOSED", row.getStatus());
    }

    @Test
    void failedConditionalCloseOrReleaseNeverRecordsSuccess() throws Exception {
        var row = locked("PENDING_PAYMENT");
        row.setItems(json.writeValueAsString(List.of(item)));
        when(orders.close("id", "TIMEOUT")).thenReturn(0, 1);
        assertThrows(ResponseStatusException.class, () -> processor.handle("id"));
        verify(orders, never()).release(any());
        assertThrows(IllegalStateException.class, () -> processor.handle("id"));
        verify(events, never()).handled(anyString());
    }

    @Test
    void ordinaryCancellationStillRequiresPendingStatusAndPreservesReason() throws Exception {
        var verifying = locked("PAYMENT_VERIFYING");
        assertEquals(409, assertThrows(ResponseStatusException.class,
                () -> closure.closeLocked(verifying, false)).getStatusCode().value());
        var row = locked("PENDING_PAYMENT");
        row.setDeadline(Long.MAX_VALUE);
        row.setItems(json.writeValueAsString(List.of(item)));
        closure.closeLocked(row, true);
        verifyNoInteractions(orders);
        when(orders.close("id", "CUSTOMER")).thenReturn(1);
        when(orders.release(item)).thenReturn(1);
        closure.closeLocked(row, false);
        closure.closeLocked(row, false);
        assertEquals("CUSTOMER", row.getCloseReason());
        verify(orders).release(item);
    }
}
