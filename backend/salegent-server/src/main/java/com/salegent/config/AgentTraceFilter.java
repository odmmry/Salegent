package com.salegent.config;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;
import org.springframework.web.servlet.HandlerMapping;

/** 沿用 Agent 请求编号。只记录路由模板，不记录查询参数、订单号、身份凭证或响应正文。 */
@Component
@Slf4j
public class AgentTraceFilter extends OncePerRequestFilter {
    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                    FilterChain chain) throws ServletException, IOException {
        String trace = request.getHeader("X-Trace-Id");
        if (trace == null || !trace.matches("[0-9a-f]{32}")) {
            chain.doFilter(request, response);
            return;
        }
        long start = System.nanoTime();
        response.setHeader("X-Trace-Id", trace);
        try (var ignored = org.slf4j.MDC.putCloseable("salegentTrace", trace)) {
            chain.doFilter(request, response);
        } finally {
            Object route = request.getAttribute(HandlerMapping.BEST_MATCHING_PATTERN_ATTRIBUTE);
            log.info("{\"event\":\"store_request\",\"trace_id\":\"{}\",\"route\":\"{}\",\"status\":{},\"elapsed_ms\":{}}",
                    trace, route, response.getStatus(), (System.nanoTime() - start) / 1_000_000);
        }
    }
}
