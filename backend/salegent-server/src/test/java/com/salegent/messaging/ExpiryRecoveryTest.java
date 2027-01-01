package com.salegent.messaging;

import com.salegent.mapper.ExpiryMapper;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.CannotGetJdbcConnectionException;

import java.util.List;
import java.util.Set;
import java.util.stream.IntStream;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class ExpiryRecoveryTest {
    private final ExpiryMapper events = mock(ExpiryMapper.class);
    private final ExpiryProcessor processor = mock(ExpiryProcessor.class);
    private final ExpiryLeases leases = mock(ExpiryLeases.class);
    private final ExpiryRecovery worker = new ExpiryRecovery(events, processor, leases, true, 2);
    private final List<String> ids = List.of("a", "b");

    @AfterEach
    void stop() {
        worker.stop();
    }

    @Test
    void partialClaimMustNotReachProcessor() {
        var real = new ExpiryLeases(events);
        assertThrows(IllegalArgumentException.class, () -> real.acquireRecovery(0));
        assertThrows(IllegalArgumentException.class, () -> real.acquireRecovery(65));
        when(events.dueForRecovery(2)).thenReturn(ids);
        when(events.leaseRecovery(ids)).thenReturn(1);
        assertThrows(IllegalStateException.class, () -> real.acquireRecovery(2));
    }

    @Test
    void boundedPollEvenWhenMoreAreWaitingAndBrokerAlreadyProcessedSome() {
        var batches = IntStream.range(0, 5).mapToObj(i -> List.of("a" + i, "b" + i)).iterator();
        when(leases.acquireRecovery(2)).thenAnswer(call -> batches.next());
        when(processor.handleBatch(anyList())).thenAnswer(call -> Set.of(call.<List<String>>getArgument(0).getFirst()));
        worker.reconcile();
        verify(leases, times(4)).acquireRecovery(2);
        verify(processor, times(4)).handleBatch(anyList());
        verify(processor, never()).handle(anyString());
        verifyNoInteractions(events);
    }

    @Test
    void onlyFailingSingleIsDeferredAndDuplicatesAreIgnored() {
        when(leases.acquireRecovery(2)).thenReturn(ids);
        when(processor.handleBatch(ids)).thenThrow(new IllegalStateException("partial"));
        when(processor.handle("a")).thenThrow(new IllegalStateException("poison"));
        when(processor.handle("b")).thenReturn(false);
        worker.reconcile();
        verify(processor).handle("b");
        verify(events).deferRecovery("a");
        verifyNoMoreInteractions(events);
        verify(leases).acquireRecovery(2);
    }

    @Test
    void outageStopsThisPollAndCanResumeWithoutPerOrderRetries() {
        when(leases.acquireRecovery(2)).thenReturn(ids);
        when(processor.handleBatch(ids)).thenThrow(new CannotGetJdbcConnectionException("offline"));
        worker.reconcile();
        verify(leases).acquireRecovery(2);
        verify(processor, never()).handle(anyString());
        verifyNoInteractions(events);
        doReturn(List.of("c")).when(leases).acquireRecovery(2);
        when(processor.handleBatch(List.of("c"))).thenReturn(Set.of("c"));
        worker.reconcile();
        verify(processor).handleBatch(List.of("c"));
    }

    @Test
    void disabledBatchUsesOriginalPublishedReceiptClaimsOnly() {
        var legacy = new ExpiryRecovery(events, processor, leases, false, 2);
        try {
            when(events.overdueReceipts()).thenReturn(ids);
            when(events.claimRecovery("b")).thenReturn(1);
            legacy.reconcile();
            verify(processor).handle("b");
            verifyNoMoreInteractions(processor);
            verifyNoInteractions(leases);
        } finally {
            legacy.stop();
        }
    }
}
