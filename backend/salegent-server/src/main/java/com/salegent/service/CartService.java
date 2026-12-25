package com.salegent.service;

import com.salegent.vo.CartVO;

public interface CartService {
    CartVO list(long customerId);
    CartVO add(long customerId, String skuId);
    CartVO add(long customerId, String skuId, Long expectedUnitFen);
    CartVO subtract(long customerId, String skuId);
    CartVO remove(long customerId, String skuId);
}
