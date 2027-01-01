package com.salegent.mapper;

import com.salegent.entity.OrderRow;
import com.salegent.vo.OrderVO.Line;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import java.util.List;

@Mapper
public interface OrderMapper {
    void saveProposal(OrderRow row);
    OrderRow lockProposal(@Param("owner") long owner, @Param("id") String id);
    int discardProposal(@Param("owner") long owner, @Param("id") String id);
    OrderRow existing(@Param("id") String id);
    List<OrderRow> history(@Param("owner") long owner);
    OrderRow findOwned(@Param("owner") long owner, @Param("id") String id);
    OrderRow lockOrder(@Param("owner") long owner, @Param("id") String id);
    Integer lockQuantity(@Param("owner") long owner, @Param("sku") String sku);
    String lockListing(@Param("sku") String sku);
    int reserve(Line line);
    int release(Line line);
    void insert(OrderRow row);
    int close(@Param("id") String id, @Param("reason") String reason);
    List<OrderRow> due(@Param("now") long now);
    List<OrderRow> warehouse();
    OrderRow forTracking(@Param("id") String id);
    String orderByTracking(@Param("number") String number);
    int fillEvents(@Param("id") String id, @Param("transit") Long transit, @Param("delivery") Long delivery);
    OrderRow lockShipment(@Param("id") String id);
    int advance(@Param("id") String id, @Param("expected") String expected, @Param("target") String target);
    void pack(@Param("id") String id);
    int track(@Param("id") String id, @Param("target") String target, @Param("tracking") String tracking);
    int dispatch(Line line);
    int discardExpired(@Param("now") long now);
}
