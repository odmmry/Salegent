package com.salegent.service.impl;

import com.salegent.dto.PaymentDTO;
import com.salegent.entity.Payment;
import com.salegent.mapper.*;
import com.salegent.client.GatewayClient;
import org.springframework.transaction.support.TransactionTemplate;
import com.salegent.service.PaymentService;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;
import java.util.UUID;
import static org.springframework.http.HttpStatus.*;

@Service
@Profile("mysql")
@RequiredArgsConstructor
public class PaymentServiceImpl implements PaymentService {
    private final OrderMapper orders;
    private final PaymentMapper payments;
    private final GatewayClient gateway;
    private final TransactionTemplate transaction;

    /** 受理与关单争用同一订单行。支付任务和订单状态一起提交，后台在事务外联系网关。 */
    @Transactional
    public String submit(long owner, String orderId, PaymentDTO request) {
        if (request.requestId() == null || request.scenario() == null)
            throw new ResponseStatusException(BAD_REQUEST, "请指定操作编号和模拟场景");
        var order = orders.lockOrder(owner, orderId);
        if (order == null) throw new ResponseStatusException(NOT_FOUND, "订单不存在");
        String key = request.requestId().toString();
        Payment previous = payments.previous(orderId, key);
        if (previous != null) return previous.getPaymentId();
        if (payments.accept(orderId) != 1)
            throw new ResponseStatusException(CONFLICT, "订单已过期或状态已变化，请刷新订单");
        Payment payment = new Payment();
        payment.setOrderId(orderId);
        payment.setRequestId(key);
        payment.setAmountFen(order.getTotalFen());
        payment.setPaymentId(UUID.randomUUID().toString());
        payment.setScenario(request.scenario().name());
        payments.record(payment);
        return payment.getPaymentId();
    }

    /** 通知仅提供支付单号。主动查单与通知走同一处理函数，未知结果保留预占。 */
    public void reconcile(String paymentId) {
        Payment local = payments.lookup(paymentId);
        if (local == null || !"PROCESSING".equals(local.getStatus())) return;
        payments.defer(paymentId);
        Payment result = gateway.query(paymentId);
        if (result == null) result = gateway.submit(local);
        if (result == null || !paymentId.equals(result.getPaymentId()))
            throw new IllegalStateException("网关返回错误的支付单号");
        if ("PROCESSING".equals(result.getStatus())) return;
        Payment verified = result;
        transaction.executeWithoutResult(tx -> applyResult(local, verified));
    }

    /** 查单时不持有数据库锁。确认终态时再锁订单，重复通知不能重复收款。 */
    private void applyResult(Payment local, Payment result) {
        String paymentId = local.getPaymentId();
        var order = orders.lockOrder(local.getCustomerId(), local.getOrderId());
        boolean success = "SUCCESS".equals(result.getStatus());
        if (!local.getOrderId().equals(result.getOrderId()) || local.getAmountFen() != result.getAmountFen()
                || order.getTotalFen() != local.getAmountFen() || !"CNY".equals(result.getCurrency())
                || !result.getCurrency().equals(local.getCurrency())
                || (success && (result.getTransactionId() == null || result.getTransactionId().isBlank()))
                || (!success && !"FAILED".equals(result.getStatus()))) {
            throw new IllegalStateException("支付结果核对失败 " + paymentId);
        }
        if (payments.finish(result) == 0) return;
        if (payments.resolve(local.getOrderId(), success ? "PAID" : "PENDING_PAYMENT") != 1)
            throw new IllegalStateException("订单状态与支付记录冲突 " + paymentId);
    }
}
