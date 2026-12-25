package com.salegent.tracking;

import org.junit.jupiter.api.Test;
import org.springframework.web.server.ResponseStatusException;
import static com.salegent.tracking.Track.Stage.*;
import static org.junit.jupiter.api.Assertions.*;

class TrackTest {
    private final Track initial = new Track("SIM-" + "A".repeat(32), 100, null, null, 0);

    @Test
    void repeatWithoutTimestampReturnsOriginalTime() {
        var notice = new Track.Notice(100, null);
        var arrived = initial.record(IN_TRANSIT, notice, 110);
        assertSame(arrived, arrived.record(IN_TRANSIT, notice, 150));
        assertEquals(110L, arrived.transitAt());
        assertEquals(1, arrived.revision());
    }

    @Test
    void earlierEventFillsGapWithoutUndoingDelivery() {
        var received = initial.record(DELIVERED, new Track.Notice(100, 140L), 160);
        var both = received.record(IN_TRANSIT, new Track.Notice(100, 115L), 180);
        assertEquals(140L, both.deliveredAt());
        assertEquals(115L, both.transitAt());
        assertEquals(2, both.revision());
        assertThrows(ResponseStatusException.class,
                () -> received.record(IN_TRANSIT, new Track.Notice(100, 141L), 180));
    }

    @Test
    void incompatibleTimestampsAreRejected() {
        var active = initial.record(IN_TRANSIT, new Track.Notice(100, 120L), 150);
        for (var invalid : new Track.Notice[]{new Track.Notice(200, 220L), new Track.Notice(100, 99L),
                new Track.Notice(100, 160L), new Track.Notice(100, 110L)})
            assertThrows(ResponseStatusException.class, () -> active.record(DELIVERED, invalid, 155));
        assertThrows(ResponseStatusException.class,
                () -> active.record(IN_TRANSIT, new Track.Notice(100, 125L), 155));
    }
}
