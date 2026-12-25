package com.salegent.dto;

import java.util.List;

public record ProductSearchDTO(String category, List<AttributeFilter> filters, String after,
                               Long budgetFen, List<String> ids, String brand) {}
