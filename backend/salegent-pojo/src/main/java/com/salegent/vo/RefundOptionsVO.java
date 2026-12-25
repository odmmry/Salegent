package com.salegent.vo;

import java.util.List;

/** 当前可申请的售后方式和原订单计价依据。试算不会占用可退额度。 */
public record RefundOptionsVO(String orderId, String status, String mode, long wholeFen,
                              List<Item> items) {
    public record Item(String skuId, String name, String specs, long unitFen,
                       int quantity, int returnable, boolean processing, int exchangeable) {}
}
