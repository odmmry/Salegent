package com.salegent.dto;

import java.util.List;

/** 只接受公开品类字段和方向，路径、数值类型、商品可售状态均由商城确定。 */
public record ProductRankingDTO(String category, List<AttributeFilter> filters, Long budgetFen,
                                String brand, List<Order> preferences, String diversity, int limit) {
    public record Order(String field, String direction) {}
}
