package com.salegent.mapper;

import com.salegent.entity.OrderRow;
import org.apache.ibatis.annotations.*;
import java.util.List;

/** 一个订单对应一个到期事件。短事务领取，等待 RabbitMQ 确认时不持有数据库锁。 */
@Mapper
public interface ExpiryMapper {
    @Insert("INSERT INTO expiry_outbox(order_id,next_attempt) VALUES(#{id},UNIX_TIMESTAMP())")
    void enqueue(String id);

    @Insert("INSERT INTO expiry_outbox(order_id,next_attempt,recover_at) VALUES(#{id},UNIX_TIMESTAMP(),#{deadline}+5)")
    void enqueueWithDeadline(@Param("id") String id, @Param("deadline") long deadline);

    // 只锁事件，不与支付争订单锁。旧写入方可能没有 recover_at，绝不能仅凭索引值关单。
    @Select("""
        SELECT e.order_id FROM expiry_outbox e FORCE INDEX (idx_expiry_recovery)
        STRAIGHT_JOIN sale_order o ON o.order_id=e.order_id
        WHERE e.handled_at IS NULL AND e.recover_at<=UNIX_TIMESTAMP()
          AND o.deadline<=UNIX_TIMESTAMP()-5
        ORDER BY e.recover_at,e.order_id LIMIT #{size} FOR UPDATE OF e SKIP LOCKED
        """)
    List<String> dueForRecovery(int size);

    @Update("""
        <script>
        UPDATE expiry_outbox FORCE INDEX (PRIMARY) SET recover_at=UNIX_TIMESTAMP()+5
        WHERE handled_at IS NULL AND recover_at &lt;= UNIX_TIMESTAMP() AND order_id IN
          <foreach collection="ids" item="id" open="(" close=")" separator=",">#{id}</foreach>
        </script>
        """)
    int leaseRecovery(@Param("ids") List<String> ids);

    // 仅隔离明确失败的单条。已发布行同步旧补偿器的冷却时间，不改发布中的令牌和重试时间。
    @Update("""
        UPDATE expiry_outbox SET recover_at=UNIX_TIMESTAMP()+30,
          next_attempt=IF(published_at IS NULL,next_attempt,UNIX_TIMESTAMP()+30)
        WHERE order_id=#{id} AND handled_at IS NULL
        """)
    int deferRecovery(String id);

    // idx_delivery 的前三列加隐式主键。仅锁事件行，不把支付和订单行锁带入发布。
    @Select("""
        SELECT e.order_id, o.deadline
        FROM expiry_outbox e FORCE INDEX (idx_delivery)
        STRAIGHT_JOIN sale_order o ON o.order_id=e.order_id
        WHERE e.published_at IS NULL AND e.handled_at IS NULL AND e.next_attempt <= UNIX_TIMESTAMP()
        ORDER BY e.next_attempt,e.order_id LIMIT #{size} FOR UPDATE OF e SKIP LOCKED
        """)
    List<OrderRow> pending(int size);

    @Update("""
        <script>
        UPDATE expiry_outbox FORCE INDEX (PRIMARY)
        SET claim=#{token},next_attempt=UNIX_TIMESTAMP()+15,attempts=attempts+1
        WHERE order_id IN
          <foreach collection="rows" item="r" open="(" close=")" separator=",">#{r.orderId}</foreach>
          AND published_at IS NULL AND handled_at IS NULL AND next_attempt &lt;= UNIX_TIMESTAMP()
        </script>
        """)
    int claim(@Param("rows") List<OrderRow> rows, @Param("token") String token);

    // 消费可能先于确认。只核对租约，不覆盖 handled_at，不以已消费为由漏记确认。
    @Update("""
        <script>
        UPDATE expiry_outbox FORCE INDEX (PRIMARY)
        SET published_at=UNIX_TIMESTAMP(),claim=NULL,
            next_attempt=GREATEST(UNIX_TIMESTAMP(),CASE order_id
              <foreach collection="rows" item="r"> WHEN #{r.orderId} THEN #{r.deadline} </foreach>
            END)+5
        WHERE claim=#{token} AND order_id IN
          <foreach collection="rows" item="r" open="(" close=")" separator=",">#{r.orderId}</foreach>
        </script>
        """)
    int confirmed(@Param("rows") List<OrderRow> rows, @Param("token") String token);

    // 发布后的 next_attempt 是最早核对时间。旧版本未记录此时间，因此还要核对真实截止时间。
    @Select("""
        SELECT e.order_id FROM expiry_outbox e FORCE INDEX (idx_expiry_receipt)
        STRAIGHT_JOIN sale_order o ON o.order_id=e.order_id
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
        SELECT o.order_id,o.status,o.deadline,
               CASE WHEN o.status='PENDING_PAYMENT' THEN CAST(p.items AS CHAR) END AS items
        FROM expiry_outbox e
        STRAIGHT_JOIN sale_order o ON o.order_id=e.order_id
        STRAIGHT_JOIN checkout_proposal p ON p.proposal_id=o.proposal_id
        WHERE e.order_id=#{id} AND e.handled_at IS NULL FOR UPDATE OF e, o
        """)
    OrderRow lockUnprocessed(String id);

    @Update("UPDATE expiry_outbox SET handled_at=UNIX_TIMESTAMP() WHERE order_id=#{id} AND handled_at IS NULL")
    int handled(String id);

    // 按主键顺序锁定事件及对应订单，单批按通道限流。支付和取消仍争用同一订单行。
    @Select("""
        <script>
        SELECT o.order_id,o.status,o.deadline,
               CASE WHEN o.status='PENDING_PAYMENT' THEN CAST(p.items AS CHAR) END AS items
        FROM expiry_outbox e FORCE INDEX (PRIMARY)
        STRAIGHT_JOIN sale_order o ON o.order_id=e.order_id
        STRAIGHT_JOIN checkout_proposal p ON p.proposal_id=o.proposal_id
        WHERE e.handled_at IS NULL AND e.order_id IN
          <foreach collection="ids" item="id" open="(" close=")" separator=",">#{id}</foreach>
        ORDER BY e.order_id FOR UPDATE OF e, o
        </script>
        """)
    List<OrderRow> lockBatch(@Param("ids") List<String> ids);

    @Update("""
        <script>
        UPDATE sale_order FORCE INDEX (PRIMARY) SET status='CLOSED',close_reason='TIMEOUT'
        WHERE status='PENDING_PAYMENT' AND deadline &lt;= #{now} AND order_id IN
          <foreach collection="ids" item="id" open="(" close=")" separator=",">#{id}</foreach>
        </script>
        """)
    int closeDue(@Param("ids") List<String> ids, @Param("now") long now);

    record Release(String sku, int quantity) {}

    @Update("""
        <script>
        UPDATE inventory FORCE INDEX (PRIMARY)
        SET reserved=reserved-CASE sku_id
          <foreach collection="items" item="r"> WHEN #{r.sku} THEN #{r.quantity} </foreach>
        END
        WHERE sku_id IN
          <foreach collection="items" item="r" open="(" close=")" separator=",">#{r.sku}</foreach>
        AND reserved &gt;= CASE sku_id
          <foreach collection="items" item="r"> WHEN #{r.sku} THEN #{r.quantity} </foreach>
        END ORDER BY sku_id
        </script>
        """)
    int releaseBatch(@Param("items") List<Release> items);

    @Update("""
        <script>
        UPDATE expiry_outbox FORCE INDEX (PRIMARY) SET handled_at=UNIX_TIMESTAMP()
        WHERE handled_at IS NULL AND order_id IN
          <foreach collection="ids" item="id" open="(" close=")" separator=",">#{id}</foreach>
        </script>
        """)
    int handleBatch(@Param("ids") List<String> ids);
}
