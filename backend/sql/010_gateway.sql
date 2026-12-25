-- 支付尝试同时充当待投递任务。旧单从本地模拟表恢复原演练场景。
SET @ddl = IF(EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema=DATABASE()
    AND table_name='payment_attempt' AND column_name='scenario'), 'DO 0',
    'ALTER TABLE payment_attempt ADD COLUMN scenario VARCHAR(24) NULL');
PREPARE migration FROM @ddl;
EXECUTE migration;
DEALLOCATE PREPARE migration;
UPDATE payment_attempt a JOIN mock_payment m ON a.payment_id=m.payment_id
SET a.scenario=m.scenario WHERE a.scenario IS NULL;
