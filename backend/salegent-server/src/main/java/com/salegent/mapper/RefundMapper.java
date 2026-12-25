package com.salegent.mapper;

import com.salegent.entity.Refund;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import java.util.List;

@Mapper
public interface RefundMapper {
    List<Refund> list(@Param("owner") Long owner, @Param("order") String order);
    boolean paymentMatches(@Param("orderId") String order);
    int insert(Refund refund);
    int change(Refund refund);
    int addExchange(Refund r);
    int reserveNew(Refund r);
    int releaseNew(Refund r);
    int isolate(Refund r);
    int dispatch(Refund r);
    int track(Refund r);
    int complete(Refund r);
    int restock(Refund refund);
    List<Refund> due();
    int claim(@Param("id") String id);
}
