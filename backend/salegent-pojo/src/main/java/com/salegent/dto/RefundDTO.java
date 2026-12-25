package com.salegent.dto;

import java.util.UUID;

public record RefundDTO(UUID requestId, String skuId, int quantity, String reason, boolean exchange) {}
