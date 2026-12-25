package com.salegent.service.impl;

import com.salegent.dto.PriceUpdateDTO;
import com.salegent.exception.PriceException;
import com.salegent.exception.ProductNotFoundException;
import com.salegent.mapper.PriceMapper;
import com.salegent.service.PriceService;
import com.salegent.vo.PriceVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.util.List;

/** 改价与历史记录必须一起成功，运费和库存不参与本次修改。 */
@Service
@Profile("mysql")
@RequiredArgsConstructor
public class PriceServiceImpl implements PriceService {

    private final PriceMapper priceMapper;

    @Override
    public List<PriceVO> list() {
        return priceMapper.list();
    }

    @Override
    @Transactional
    public PriceVO updatePrice(String skuId, PriceUpdateDTO dto) {
        int priceFen = toFen(dto.getPrice());
        String version = dto.getQuoteVersion();
        if (version == null || !version.matches("[1-9][0-9]{0,9}") || Long.parseLong(version) > Integer.MAX_VALUE) {
            throw new PriceException("报价版本无效");
        }

        PriceVO before = priceMapper.getById(skuId);
        if (before == null) {
            throw new ProductNotFoundException("商品配置不存在");
        }
        if (before.getQuoteVersion() != Integer.parseInt(version)) {
            throw PriceException.conflict();
        }
        if (before.getPriceFen() == priceFen) {
            throw new PriceException("新售价与当前售价相同");
        }

        int updated = priceMapper.updatePrice(skuId, priceFen, before.getQuoteVersion());
        if (updated != 1) {
            throw PriceException.conflict();
        }
        priceMapper.insertHistory(before, priceFen);
        return priceMapper.getById(skuId);
    }

    /** 精确换算为分，拒绝超出数据库整数范围或需要舍入的金额。 */
    private int toFen(String price) {
        if (price == null || !price.matches("[0-9]{1,8}([.][0-9]{1,2})?")) {
            throw new PriceException("请输入有效售价，最多两位小数");
        }
        long fen = new BigDecimal(price).movePointRight(2).longValueExact();
        if (fen < 1 || fen > Integer.MAX_VALUE) {
            throw new PriceException("售价须在 0.01 至 21474836.47 元之间");
        }
        return (int) fen;
    }
}
