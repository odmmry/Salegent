-- 查找已发布但未处理的到期事件。旧数据库可重复执行。
SET @ddl = IF(EXISTS(SELECT 1 FROM information_schema.statistics
    WHERE table_schema=DATABASE() AND table_name='expiry_outbox' AND index_name='idx_expiry_receipt'),
    'DO 0', 'ALTER TABLE expiry_outbox ADD INDEX idx_expiry_receipt(handled_at,next_attempt,order_id)');
PREPARE expiry_receipt_index FROM @ddl;
EXECUTE expiry_receipt_index;
DEALLOCATE PREPARE expiry_receipt_index;
