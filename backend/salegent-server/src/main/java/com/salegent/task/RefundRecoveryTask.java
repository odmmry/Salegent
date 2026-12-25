package com.salegent.task;

import com.salegent.client.GatewayClient;
import com.salegent.mapper.RefundMapper;
import com.salegent.service.RefundService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** 领取后再发 HTTP。进程中断或响应不确定时，租期到期后沿用同一退款号。 */
@Component
@Profile("mysql")
@ConditionalOnProperty(name="salegent.gateway.worker", matchIfMissing=true)
@RequiredArgsConstructor
@Slf4j
public class RefundRecoveryTask {
    private final RefundMapper refunds;
    private final RefundService service;
    private final GatewayClient gateway;

    @Scheduled(fixedDelay = 1000)
    public void recover() {
        for (var r : refunds.due()) {
            try {
                if (refunds.claim(r.getRefundId()) == 1)
                    service.settle(r.getOrderId(), r.getRefundId(), gateway.refund(r));
            } catch (RuntimeException ex) {
                log.warn("退款暂未核实，将重试 {} {}", r.getRefundId(), ex.toString());
            }
        }
    }
}
