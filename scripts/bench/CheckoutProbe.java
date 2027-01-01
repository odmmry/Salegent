package com.salegent;

import com.zaxxer.hikari.HikariDataSource;
import com.zaxxer.hikari.metrics.IMetricsTracker;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import org.springframework.core.annotation.Order;
import org.springframework.core.Ordered;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/** Copied only into disposable benchmark builds. No request identifiers or payloads stored here. */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE)
public class CheckoutProbe extends OncePerRequestFilter {
    private final ThreadLocal<long[]> current = new ThreadLocal<>();

    public CheckoutProbe(HikariDataSource source) {
        source.setMetricsTrackerFactory((pool, stats) -> new IMetricsTracker() {
            @Override public void recordConnectionAcquiredNanos(long nanos) {
                long[] a = current.get();
                if (a != null) {
                    a[0]++;
                    a[1] += nanos;
                }
            }
        });
    }

    @Override protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                             FilterChain chain) throws ServletException, IOException {
        long[] counters = new long[2];
        current.set(counters);
        try {
            chain.doFilter(request, response);
        } finally {
            current.remove();
            request.setAttribute("poolCount", counters[0]);
            request.setAttribute("poolNanos", counters[1]);
        }
    }
}
