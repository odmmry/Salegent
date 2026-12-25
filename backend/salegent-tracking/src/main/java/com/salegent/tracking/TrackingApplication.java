package com.salegent.tracking;

import jakarta.servlet.*;
import jakarta.servlet.http.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.Bean;
import org.springframework.web.filter.OncePerRequestFilter;
import java.io.IOException;

@SpringBootApplication
public class TrackingApplication {
    public static void main(String[] args) {
        SpringApplication.run(TrackingApplication.class, args);
    }

    /** 仅限本机服务调用。承运方模拟器不接收顾客和员工令牌。 */
    @Bean
    OncePerRequestFilter serviceAccess(@Value("${SALEGENT_TRACKING_KEY}") String key) {
        if (key.isBlank() || key.length() < 32) throw new IllegalStateException("请配置独立物流服务密钥");
        return new OncePerRequestFilter() {
            @Override
            protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
                    throws ServletException, IOException {
                response.setHeader("Cache-Control", "no-store");
                if (!"/health".equals(request.getRequestURI()) && !key.equals(request.getHeader("X-Tracking-Key"))) {
                    response.setStatus(401);
                    return;
                }
                chain.doFilter(request, response);
            }
        };
    }
}
