package com.salegent.mapper;

import com.salegent.entity.OrderRow;
import org.apache.ibatis.annotations.*;
import java.util.List;

/** 一个订单对应一个到期事件。短事务领取，等待 RabbitMQ 确认时不持有数据库锁。 */
@Mapper
public interface ExpiryMapper {
    @Insert("INSERT INTO expiry_outbox(order_id) VALUES(#{id})")
    void enqueue(String id);

    @Select("""
        SELECT e.order_id, o.deadline FROM expiry_outbox e JOIN sale_order o USING(order_id)
        WHERE e.published_at IS NULL AND e.handled_at IS NULL AND e.next_attempt <= UNIX_TIMESTAMP()
        ORDER BY e.next_attempt,o.deadline LIMIT 32
        """)
    List<OrderRow> pending();

    @Update("""
        UPDATE expiry_outbox SET claim=#{token},next_attempt=UNIX_TIMESTAMP()+15,attempts=attempts+1
        WHERE order_id=#{id} AND published_at IS NULL AND handled_at IS NULL AND next_attempt<=UNIX_TIMESTAMP()
        """)
    int claim(@Param("id") String id, @Param("token") String token);

    @Update("""
        UPDATE expiry_outbox SET published_at=UNIX_TIMESTAMP(),claim=NULL,
            next_attempt=GREATEST(#{deadline},UNIX_TIMESTAMP())+5
        WHERE order_id=#{id} AND claim=#{token}
        """)
    int confirmed(@Param("id") String id, @Param("token") String token, @Param("deadline") long deadline);

    // 发布后的 next_attempt 是最早核对时间。旧版本未记录此时间，因此还要核对真实截止时间。
    @Select("""
        SELECT e.order_id FROM expiry_outbox e JOIN sale_order o USING(order_id)
        WHERE e.handled_at IS NULL AND e.next_attempt<=UNIX_TIMESTAMP()
          AND e.published_at IS NOT NULL AND o.deadline<=UNIX_TIMESTAMP()-5
        ORDER BY e.next_attempt,e.order_id LIMIT 32
        """)
    List<String> overdueReceipts();

    @Update("""
        UPDATE expiry_outbox SET next_attempt=UNIX_TIMESTAMP()+30
        WHERE order_id=#{id} AND published_at IS NOT NULL AND handled_at IS NULL
          AND next_attempt<=UNIX_TIMESTAMP()
        """)
    int claimRecovery(String id);

    @Select("""
        SELECT p.customer_id,o.deadline,o.order_id FROM expiry_outbox e
        JOIN sale_order o USING(order_id) JOIN checkout_proposal p USING(proposal_id)
        WHERE e.order_id=#{id} AND e.handled_at IS NULL FOR UPDATE
        """)
    OrderRow lockUnprocessed(String id);

    @Update("UPDATE expiry_outbox SET handled_at=UNIX_TIMESTAMP() WHERE order_id=#{id}")
    int handled(String id);
}
