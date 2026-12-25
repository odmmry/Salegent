package com.salegent.mapper;

import com.salegent.entity.PaymentInquiry;
import org.apache.ibatis.annotations.*;
import java.util.List;

@Mapper
public interface PaymentInquiryMapper {
    @Select("SELECT ticket_id,order_id,snapshot,reply,created_at FROM payment_inquiry WHERE order_id=#{id}")
    PaymentInquiry find(String id);

    @Insert("INSERT INTO payment_inquiry(ticket_id,order_id,snapshot,created_at) VALUES(#{ticketId},#{orderId},#{snapshot},UNIX_TIMESTAMP())")
    void insert(PaymentInquiry row);

    @Select("SELECT ticket_id,order_id,snapshot,reply,created_at FROM payment_inquiry ORDER BY reply IS NULL DESC,created_at DESC")
    List<PaymentInquiry> list();

    @Update("UPDATE payment_inquiry SET reply=#{text},employee_id=#{staff},replied_at=UNIX_TIMESTAMP() WHERE ticket_id=#{id} AND reply IS NULL")
    int reply(@Param("id") String id, @Param("text") String text, @Param("staff") long staff);
}
