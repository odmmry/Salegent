package com.salegent.entity;

import lombok.Data;

/** 商城和模拟渠道核对的字段。金额使用分，时间使用 Unix 秒。 */
@Data
public class Payment {
    private String paymentId;
    private String orderId;
    private String requestId;
    private String transactionId;
    private String currency;
    private long amountFen;
    private String status;
    private String scenario;
    private long customerId;
    private long deadline;
}
