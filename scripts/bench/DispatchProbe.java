package com.salegent;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.sql.Statement;
import java.util.Arrays;
import java.util.concurrent.Executor;
import java.util.stream.Collectors;
import org.apache.catalina.Lifecycle;
import org.apache.ibatis.executor.statement.StatementHandler;
import org.apache.ibatis.mapping.MappedStatement;
import org.apache.ibatis.plugin.*;
import org.apache.ibatis.reflection.SystemMetaObject;
import org.apache.ibatis.session.ResultHandler;
import org.springframework.boot.web.embedded.tomcat.TomcatServletWebServerFactory;
import org.springframework.boot.web.server.WebServerFactoryCustomizer;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/** Temporary benchmark sources only. No SQL text, parameters or user identifiers. */
@Component
class DispatchProbe implements WebServerFactoryCustomizer<TomcatServletWebServerFactory> {
    static final ThreadLocal<Long> waitNanos = new ThreadLocal<>();
    static final ThreadLocal<long[]> calls = new ThreadLocal<>();

    @Override public void customize(TomcatServletWebServerFactory factory) {
        factory.addConnectorCustomizers(connector -> connector.addLifecycleListener(event -> {
            if (!Lifecycle.AFTER_START_EVENT.equals(event.getType())) return;
            var handler = connector.getProtocolHandler();
            Executor original = handler.getExecutor();
            // Keep Tomcat's own queue, task policy and pool. Time submission through worker entry.
            handler.setExecutor(task -> {
                long start = System.nanoTime();
                original.execute(() -> {
                    waitNanos.set(System.nanoTime() - start);
                    try { task.run(); } finally { waitNanos.remove(); }
                });
            });
        }));
    }
}

@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 1)
class SpanFilter extends OncePerRequestFilter {
    @Override protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                             FilterChain chain) throws ServletException, IOException {
        Long wait = DispatchProbe.waitNanos.get();
        DispatchProbe.waitNanos.remove(); // attribute a task's wait only once
        long[] record = new long[12];
        DispatchProbe.calls.set(record);
        try {
            chain.doFilter(request, response);
        } finally {
            DispatchProbe.calls.remove();
            request.setAttribute("dispatchNs", wait == null ? "-" : wait);
            request.setAttribute("statements", Arrays.stream(record).mapToObj(Long::toString)
                    .collect(Collectors.joining(",")));
        }
    }
}

@Component
@Intercepts({
    @Signature(type = StatementHandler.class, method = "query", args = {Statement.class, ResultHandler.class}),
    @Signature(type = StatementHandler.class, method = "update", args = {Statement.class})
})
class SqlProbe implements Interceptor {
    @Override public Object intercept(Invocation invocation) throws Throwable {
        long[] record = DispatchProbe.calls.get();
        if (record == null) return invocation.proceed();
        var statement = (MappedStatement) SystemMetaObject.forObject(invocation.getTarget())
                .getValue("delegate.mappedStatement");
        int bucket = switch (statement.getId()) {
            case "com.salegent.mapper.CartMapper.claimAdd" -> 0;
            case "com.salegent.mapper.CartMapper.replayedAdd" -> 1;
            case "com.salegent.mapper.CartMapper.add" -> 2;
            case "com.salegent.mapper.CartMapper.list" -> 3;
            default -> statement.getId().contains(".CartMapper.") ? 4 : 5;
        };
        long start = System.nanoTime();
        try { return invocation.proceed(); }
        finally {
            record[bucket * 2]++;
            record[bucket * 2 + 1] += System.nanoTime() - start;
        }
    }
}
