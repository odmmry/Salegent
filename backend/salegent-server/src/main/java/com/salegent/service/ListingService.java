package com.salegent.service;

import com.salegent.dto.ListingDTO;

/** 只设置指定层级的开关，实际展示要求两个开关都打开。 */
public interface ListingService {
    enum Target { SPU, SKU }

    void change(Target type, String id, ListingDTO request);
}
