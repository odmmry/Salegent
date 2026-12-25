package com.salegent.service;

import com.salegent.dto.PaymentDTO;

public interface PaymentService {
    String submit(long owner, String orderId, PaymentDTO request);
    void reconcile(String paymentId);
}
