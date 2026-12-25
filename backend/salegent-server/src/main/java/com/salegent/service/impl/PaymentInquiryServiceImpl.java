package com.salegent.service.impl;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.client.GatewayClient;
import com.salegent.entity.*;
import com.salegent.mapper.*;
import com.salegent.service.PaymentInquiryService;
import com.salegent.vo.PaymentReviewVO;
import com.salegent.vo.PaymentReviewVO.Ticket;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.client.RestClientException;
import org.springframework.web.server.ResponseStatusException;

import java.util.*;
import static org.springframework.http.HttpStatus.*;

@Service
@Profile("mysql")
@RequiredArgsConstructor
public class PaymentInquiryServiceImpl implements PaymentInquiryService {
    private final OrderMapper orders;
    private final PaymentMapper payments;
    private final RefundMapper refunds;
    private final PaymentInquiryMapper tickets;
    private final GatewayClient gateway;
    private final TransactionTemplate transaction;
    private final ObjectMapper json;

    private record Snapshot(OrderRow order, List<Payment> attempts, List<Refund> refunds, Ticket ticket) {}
    private static Ticket ticket(PaymentInquiry row) {
        return row == null ? null : new Ticket(row.getTicketId(), row.getReply());
    }

    /** 本地各表在同一事务内读取。网关请求在事务结束后进行，不持锁等待外部服务。 */
    public PaymentReviewVO review(long owner, String id, boolean verify) {
        Snapshot local = transaction.execute(tx -> {
            OrderRow row = orders.findOwned(owner, id);
            if (row == null) throw new ResponseStatusException(NOT_FOUND, "订单不存在");
            return new Snapshot(row, payments.attempts(id), refunds.list(owner, id), ticket(tickets.find(id)));
        });
        Check check = new Check("LOCAL", null);
        if (verify) {
            try {
                check = reconcile(id, local.order.getTotalFen(), local.attempts, gateway.statement(id));
            } catch (RestClientException | IllegalStateException ex) {
                check = new Check("UNAVAILABLE", null);
            }
        }
        int recorded = 0, failed = 0;
        for (Payment attempt : local.attempts) {
            if ("SUCCESS".equals(attempt.getStatus())) recorded++;
            if ("FAILED".equals(attempt.getStatus())) failed++;
        }
        long returned = 0, pending = 0;
        for (Refund r : local.refunds) {
            if (r.isExchange()) continue;
            if ("REFUNDED".equals(r.getStatus())) returned += r.getAmountFen();
            else if (!"REJECTED".equals(r.getStatus())) pending += r.getAmountFen();
        }
        long due = local.order.getTotalFen();
        Long gross = check.count == null ? null : Math.multiplyExact(due, check.count);
        return new PaymentReviewVO(id, due, local.attempts.size(), recorded, failed, check.verdict,
                check.count, gross, gross == null ? null : Math.max(0, gross - due), returned, pending, local.ticket);
    }

    record Check(String verdict, Integer count) {}

    /** 只统计本人订单已关联的支付单。平台若把一次失败重试也记成成功，单独报告超额，不写商城支付状态。 */
    static Check reconcile(String id, long due, List<Payment> local, GatewayClient.Statement statement) {
        Check unknown = new Check("MISMATCH", null);
        if (statement == null || !id.equals(statement.orderId()) || statement.payments() == null) return unknown;
        Map<String, Payment> attempts = new HashMap<>();
        for (Payment p : local) {
            if (!matches(id, due, p) || attempts.put(p.getPaymentId(), p) != null) return unknown;
        }
        Set<String> transactions = new HashSet<>();
        boolean pending = false, conflict = false;
        for (Payment p : statement.payments()) {
            if (!matches(id, due, p)) return unknown;
            Payment internal = attempts.remove(p.getPaymentId());
            if (internal == null) return unknown;
            if ("SUCCESS".equals(p.getStatus())) {
                String tid = p.getTransactionId();
                if (tid == null || tid.isBlank() || !transactions.add(tid)) return unknown;
                if ("SUCCESS".equals(internal.getStatus()) && !tid.equals(internal.getTransactionId())) return unknown;
            } else if (p.getTransactionId() != null) return unknown;
            if ("PROCESSING".equals(p.getStatus()) || "PROCESSING".equals(internal.getStatus())) pending = true;
            else if (!p.getStatus().equals(internal.getStatus())) conflict = true;
        }
        if (attempts.values().stream().anyMatch(p -> !"PROCESSING".equals(p.getStatus()))) return unknown;
        if (pending || !attempts.isEmpty()) return new Check("PENDING", null);
        int count = transactions.size();
        if (count > 1) return new Check("EXCESS", count);
        if (conflict) return unknown;
        return new Check(count == 1 ? "SINGLE" : "NONE", count);
    }

    private static boolean matches(String id, long due, Payment p) {
        return p != null && id.equals(p.getOrderId()) && p.getPaymentId() != null && !p.getPaymentId().isBlank()
                && due > 0 && due == p.getAmountFen() && "CNY".equals(p.getCurrency())
                && p.getStatus() != null && Set.of("SUCCESS", "FAILED", "PROCESSING").contains(p.getStatus());
    }

    /** 用户点击后从服务端重查。并发提交按订单串行，复用已有工单。 */
    public Ticket open(long owner, String id) {
        PaymentReviewVO result = review(owner, id, true);
        if (result.ticket() != null) return result.ticket();
        return transaction.execute(tx -> {
            if (orders.lockOrder(owner, id) == null) throw new ResponseStatusException(NOT_FOUND, "订单不存在");
            PaymentInquiry old = tickets.find(id);
            if (old != null) return ticket(old);
            PaymentInquiry row = new PaymentInquiry();
            row.setOrderId(id);
            row.setTicketId(UUID.randomUUID().toString());
            try {
                row.setSnapshot(json.writeValueAsString(result));
            } catch (JsonProcessingException ex) {
                throw new IllegalStateException("无法保存核查结果", ex);
            }
            tickets.insert(row);
            return ticket(row);
        });
    }

    public List<PaymentInquiry> list() { return tickets.list(); }

    public void reply(String id, String text, long staff) {
        if (text == null || text.isBlank() || text.length() > 400)
            throw new ResponseStatusException(BAD_REQUEST, "请填写 1 至 400 字答复");
        if (tickets.reply(id, text.strip(), staff) != 1)
            throw new ResponseStatusException(CONFLICT, "工单不存在或已有答复，请刷新");
    }
}
