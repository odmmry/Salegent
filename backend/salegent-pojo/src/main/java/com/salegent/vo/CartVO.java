package com.salegent.vo;

import java.util.List;

/** 总件数包括暂时无法购买的商品，合计只计算当前可购买的整行。 */
public record CartVO(List<Item> items, int count, int payableCount, long totalFen) {
    public record Item(String skuId, String name, String image, String specs, int quantity,
                       int available, long unitFen, String issue) {}
}
