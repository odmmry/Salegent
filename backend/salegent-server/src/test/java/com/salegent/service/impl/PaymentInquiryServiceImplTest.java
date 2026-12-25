package com.salegent.service.impl;

import com.salegent.client.GatewayClient.Statement;
import com.salegent.entity.Payment;
import java.util.List;
import org.junit.jupiter.api.Test;
import static com.salegent.service.impl.PaymentInquiryServiceImpl.*;
import static org.junit.jupiter.api.Assertions.assertEquals;

/** 使用两份独立的账本验证查重，商城只接纳一笔成功付款。 */
class PaymentInquiryServiceImplTest {
    private static Payment payment(String id, String status, String transaction) {
        Payment row = new Payment();
        row.setOrderId("order");
        row.setAmountFen(599900L);
        row.setCurrency("CNY");
        row.setPaymentId(id);
        row.setStatus(status);
        row.setTransactionId(transaction);
        return row;
    }

    private final Payment success = payment("p2", "SUCCESS", "t2");
    private final Payment failed = payment("p1", "FAILED", null);
    private final List<Payment> local = List.of(failed, success);
    private final Check unknown = new Check("MISMATCH", null);

    private Check verify(Payment... rows) {
        return reconcile("order", 599900L, local, new Statement("order", List.of(rows)));
    }

    @Test void retryAndExcess() {
        assertEquals(new Check("SINGLE", 1), verify(success, failed));
        assertEquals(new Check("EXCESS", 2), verify(payment("p1", "SUCCESS", "t1"), success));
        assertEquals(new Check("NONE", 0), reconcile("order", 599900L, List.of(failed),
                new Statement("order", List.of(failed))));
    }

    @Test void repeatedOrConflictingReferencesAreNotTwoCharges() {
        assertEquals(unknown, verify(success, success));
        assertEquals(unknown, verify(success, payment("p1", "SUCCESS", "t2")));
        assertEquals(unknown, verify(failed, payment("p2", "SUCCESS", "wrong")));
        assertEquals(unknown, verify(success, payment("p1", "SUCCESS", null)));
        assertEquals(unknown, verify(payment("p3", "SUCCESS", "t3"), success));
    }

    @Test void missingOrUnrelatedRowsNeverProveSingleCharge() {
        assertEquals(unknown, verify(success));
        assertEquals(unknown, reconcile("order", 599900L, local, new Statement("other", local)));
        Payment other = payment("p1", "SUCCESS", "t1");
        other.setOrderId("other");
        assertEquals(unknown, verify(other, success));
        other.setOrderId("order");
        other.setCurrency("USD");
        assertEquals(unknown, verify(other, success));
        other.setCurrency("CNY");
        other.setAmountFen(1);
        assertEquals(unknown, verify(other, success));
    }

    @Test void noFinalAmountWhileEitherSideIsProcessing() {
        Payment pending = payment("p1", "PROCESSING", null);
        Check waiting = new Check("PENDING", null);
        assertEquals(waiting, verify(success, pending));
        assertEquals(waiting, reconcile("order", 599900L, List.of(pending, success),
                new Statement("order", List.of(success))));
    }
}
