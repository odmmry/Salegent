package com.salegent.entity;

import lombok.Data;

/** skuId 为空表示打包前整单退款。交易号从原支付记录关联读取。 */
@Data
public class Refund {
    private String refundId, orderId, paymentId, transactionId, requestId;
    private String skuId, reason, status, returnNo, receipt;
    private String replacementNo;
    private boolean exchange;
    private int quantity;
    private long amountFen;
}
