package com.salegent.mapper;

import com.salegent.entity.CartRow;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import java.util.List;

@Mapper
public interface CartMapper {
    record AddIntent(long customerId, String requestId, String skuId, Long expectedUnitFen, Integer expectedContentVersion) {}
    void claimAdd(AddIntent intent);
    Boolean replayedAdd(AddIntent intent);
    int purgeAddReceipts();

    List<CartRow> list(@Param("customerId") long customerId);
    Integer lockContentVersion(@Param("skuId") String skuId);
    int add(@Param("customerId") long customerId, @Param("skuId") String skuId);
    int subtract(@Param("customerId") long customerId, @Param("skuId") String skuId);
    int remove(@Param("customerId") long customerId, @Param("skuId") String skuId);
}
