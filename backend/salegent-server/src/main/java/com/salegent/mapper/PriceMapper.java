package com.salegent.mapper;

import com.salegent.vo.PriceVO;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

import java.util.List;

/** 商品价格和变更记录。 */
@Mapper
public interface PriceMapper {
    List<PriceVO> list();

    PriceVO getById(@Param("skuId") String skuId);

    int updatePrice(@Param("skuId") String skuId, @Param("priceFen") int priceFen,
                    @Param("version") int version);

    void insertHistory(@Param("before") PriceVO before, @Param("priceFen") int priceFen);
}
