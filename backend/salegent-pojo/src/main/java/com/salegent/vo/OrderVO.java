package com.salegent.vo;

import java.util.List;

/** 确认页和订单历史展示同一份快照，避免商品改价后历史金额变化。 */
public record OrderVO(String proposalId, long expiresAt, String orderId, String status,
                      Long createdAt, Long deadline, String closeReason, String transactionId, boolean hadFailure, long totalFen, List<Line> items,
                      String trackingNo, List<Event> events, boolean trackingDelayed) {
    public record Event(String status, long time) {}
    public record Line(String skuId, String name, String image, String specs, int quantity, long unitFen) {}
}
