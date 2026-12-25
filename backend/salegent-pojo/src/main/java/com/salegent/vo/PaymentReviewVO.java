package com.salegent.vo;

/** 仅返回按单汇总的结果。仅当完整平台账单核对通过时才给出收款和超额金额。 */
public record PaymentReviewVO(String orderId, long dueFen, int attempts, int recorded, int failed,
                              String verdict, Integer charges, Long grossFen, Long excessFen,
                              long refundedFen, long pendingRefundFen, Ticket ticket) {
    public record Ticket(String ticketId, String reply) {}
}
