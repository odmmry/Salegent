package com.salegent.mapper;

import com.salegent.entity.Payment;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import java.util.List;

@Mapper
public interface PaymentMapper {
    List<Payment> attempts(@Param("orderId") String orderId);
    Payment previous(@Param("orderId") String orderId, @Param("requestId") String requestId);
    int accept(@Param("orderId") String orderId);
    void record(Payment payment);
    Payment lookup(@Param("paymentId") String paymentId);
    List<String> overdue();
    void defer(@Param("paymentId") String paymentId);
    int finish(Payment payment);
    int resolve(@Param("orderId") String orderId, @Param("state") String state);
}
