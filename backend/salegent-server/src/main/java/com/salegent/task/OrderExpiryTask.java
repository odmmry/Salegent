package com.salegent.task;

import com.salegent.mapper.OrderMapper;
import com.salegent.service.OrderService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.context.annotation.Profile;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import java.time.Instant;

/** 每单独立提交，单个异常不阻塞同批次其余订单。重启后继续扫描数据库中的到期订单。 */
@Component
@Profile("mysql")
@EnableScheduling
@RequiredArgsConstructor
@Slf4j
public class OrderExpiryTask {
    private final OrderMapper mapper;
    private final OrderService orders;

    @Scheduled(fixedDelay = 30000, initialDelayString = "${salegent.order.sweep-start-ms:5000}")
    public void sweep() {
        long now = Instant.now().getEpochSecond();
        for (var row : mapper.due(now)) {
            try {
                orders.close(row.getCustomerId(), row.getOrderId(), true);
            } catch (RuntimeException ex) {
                log.error("订单超时关闭失败 {}", row.getOrderId(), ex);
            }
        }
        mapper.discardExpired(now);
    }
}
