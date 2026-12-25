package com.salegent.vo;

import com.salegent.entity.Refund;

public record RefundVO(String refundId, String orderId, String skuId, int quantity, String reason,
                       long amountFen, String status, String returnNo, String receipt, boolean exchange, String replacementNo) {
    public RefundVO(Refund r) {
        this(r.getRefundId(), r.getOrderId(), r.getSkuId(), r.getQuantity(), r.getReason(),
             r.isExchange() ? 0 : r.getAmountFen(), r.getStatus(), r.getReturnNo(), r.getReceipt(),
             r.isExchange(), r.getReplacementNo());
    }
}
