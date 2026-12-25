package com.salegent.dto;

import java.util.UUID;

/** 客户端只能选择演练场景和本次操作编号。金额与归属由商城读取。 */
public record PaymentDTO(UUID requestId, Scenario scenario) {
    public enum Scenario { SUCCESS, DECLINE, DELAYED, DUPLICATE, LOST, DROP_RESPONSE }
}
