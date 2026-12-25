package com.salegent.entity;

import lombok.Data;

/** 订单与确认单的联合查询结果。时间统一使用 Unix 秒。 */
@Data
public class OrderRow {
    private String proposalId;
    private long customerId;
    private String items;
    private long totalFen;
    private long expiresAt;
    private String orderId;
    private String status;
    private Long createdAt;
    private Long deadline;
    private String closeReason;
    private String transactionId;
    private boolean hadFailure;
    private String trackingNo;
    private Long packingAt;
    private Long shippedAt;
    private Long transitAt;
    private Long deliveredAt;
    private Long completedAt;
}
