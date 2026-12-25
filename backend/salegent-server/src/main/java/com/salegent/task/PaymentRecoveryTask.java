package com.salegent.task;

import com.salegent.mapper.PaymentMapper;
import com.salegent.service.PaymentService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** 已提交的支付尝试即持久化任务。首次投递和异常恢复使用同一个支付单号。 */
@Component
@Profile("mysql")
@ConditionalOnProperty(name="salegent.gateway.worker", matchIfMissing=true)
@RequiredArgsConstructor
@Slf4j
public class PaymentRecoveryTask {
    private final PaymentMapper payments;
    private final PaymentService service;

    @Scheduled(fixedDelay = 1000)
    public void recover() {
        for (String id : payments.overdue()) {
            try {
                service.reconcile(id);
            } catch (RuntimeException ex) {
                log.warn("支付暂未核实，将重试 {} {}", id, ex.toString());
            }
        }
    }
}
