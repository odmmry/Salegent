package com.salegent.entity;

import lombok.Data;

/** 客服工单保留提交时的核对快照。客服答复不改变交易。 */
@Data
public class PaymentInquiry {
    private String ticketId, orderId, snapshot, reply;
    private long createdAt;
}
