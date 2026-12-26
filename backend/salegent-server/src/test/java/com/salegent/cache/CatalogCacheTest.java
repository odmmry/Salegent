package com.salegent.cache;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.mapper.ProductMapper.Content;
import java.io.IOException;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

/** JVM 单层对照不得依赖 Redis。仅缓存版本匹配且加载成功的静态资料。 */
class CatalogCacheTest {
    private final AtomicInteger loads = new AtomicInteger();
    private final CatalogCache.Source source = () -> {
        loads.incrementAndGet();
        return new Content(null, List.of());
    };

    @Test
    void noCacheAlwaysLoads() throws IOException {
        CatalogCache cache = new CatalogCache(new ObjectMapper(), false, "", 0, false);
        assertFalse(cache.enabled());
        assertNotSame(cache.get("v1", source), cache.get("v1", source));
        assertEquals(2, loads.get());
    }

    @Test
    void localOnlyRespectsGenerationAndRetriesAfterFailure() throws IOException {
        CatalogCache cache = new CatalogCache(new ObjectMapper(), false, "", 0, true);
        assertTrue(cache.enabled());
        Content old = cache.get("v1", source);
        assertSame(old, cache.get("v1", source));
        assertNotSame(old, cache.get(null, source));
        assertThrows(IOException.class, () -> cache.get("v2", () -> { throw new IOException(); }));
        Content fresh = cache.get("v2", source);
        assertNotSame(old, fresh);
        assertSame(fresh, cache.get("v2", source));
        assertEquals(3, loads.get());
    }

    @Test
    void sameGenerationHasOneLoader() throws Exception {
        CatalogCache cache = new CatalogCache(new ObjectMapper(), false, "", 0, true);
        CountDownLatch start = new CountDownLatch(1);
        try (var pool = Executors.newFixedThreadPool(8)) {
            var requests = new java.util.ArrayList<java.util.concurrent.Future<Content>>();
            for (int n = 0; n < 8; n++) {
                requests.add(pool.submit(() -> {
                    start.await();
                    return cache.get("v1", source);
                }));
            }
            start.countDown();
            for (var r : requests) assertSame(requests.get(0).get(3, TimeUnit.SECONDS), r.get(3, TimeUnit.SECONDS));
            assertEquals(1, loads.get());
        }
    }
}
