-- 发布租约 next_attempt 与业务补偿独立。旧写入方不传 recover_at 时默认为 0，
-- 领取时始终联查实际订单截止时间。仅回填尚未处理的旧事件，不推迟已经领取的补偿。
SET @ddl = IF(EXISTS(SELECT 1 FROM information_schema.columns
    WHERE table_schema=DATABASE() AND table_name='expiry_outbox' AND column_name='recover_at'),
    'DO 0', 'ALTER TABLE expiry_outbox ADD COLUMN recover_at BIGINT NOT NULL DEFAULT 0');
PREPARE expiry_recovery_column FROM @ddl;
EXECUTE expiry_recovery_column;
DEALLOCATE PREPARE expiry_recovery_column;

UPDATE expiry_outbox e JOIN sale_order o ON o.order_id=e.order_id
SET e.recover_at=GREATEST(LEAST(o.deadline,9223372036854775802)+5,
    IF(e.published_at IS NULL,0,e.next_attempt))
WHERE e.handled_at IS NULL AND e.recover_at=0;

SET @ddl = IF(EXISTS(SELECT 1 FROM information_schema.statistics
    WHERE table_schema=DATABASE() AND table_name='expiry_outbox' AND index_name='idx_expiry_recovery'),
    'DO 0', 'ALTER TABLE expiry_outbox ADD INDEX idx_expiry_recovery(handled_at,recover_at,order_id)');
PREPARE expiry_recovery_index FROM @ddl;
EXECUTE expiry_recovery_index;
DEALLOCATE PREPARE expiry_recovery_index;
