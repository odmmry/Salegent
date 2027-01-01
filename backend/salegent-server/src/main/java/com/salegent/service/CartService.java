package com.salegent.service;

import com.salegent.vo.CartVO;

public interface CartService {
    CartVO list(long customerId);
    CartVO add(long customerId, String skuId);
    CartVO add(long customerId, String skuId, Long expectedUnitFen);
    CartVO add(long customerId, String skuId, Long expectedUnitFen, Integer expectedContentVersion);
    CartVO add(long customerId, String skuId, Long expectedUnitFen, Integer expectedContentVersion, String key);
    CartVO subtract(long customerId, String skuId);
    CartVO remove(long customerId, String skuId);
}
