package com.salegent.service;

import com.salegent.dto.PriceUpdateDTO;
import com.salegent.vo.PriceVO;
import java.util.List;

/** 管理端按 SKU 维护售价。 */
public interface PriceService {
    List<PriceVO> list();

    PriceVO updatePrice(String skuId, PriceUpdateDTO dto);
}
