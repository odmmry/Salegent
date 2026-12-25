-- 每次提交商品资料时更换代号。不同数据库、回滚事务和同版本并发回填不会共用新键。
CREATE TABLE IF NOT EXISTS catalog_generation (
    id TINYINT PRIMARY KEY, generation CHAR(36) NOT NULL
) ENGINE=InnoDB;
INSERT IGNORE INTO catalog_generation VALUES (1, UUID());

-- 一个订单只产生一种到期事件。发布确认与业务处理完成分开记录。
CREATE TABLE IF NOT EXISTS expiry_outbox (
    order_id CHAR(36) PRIMARY KEY,
    next_attempt BIGINT NOT NULL DEFAULT 0,
    attempts INT NOT NULL DEFAULT 0,
    claim CHAR(36) NULL,
    published_at BIGINT NULL,
    handled_at BIGINT NULL,
    INDEX idx_delivery (published_at, handled_at, next_attempt),
    FOREIGN KEY (order_id) REFERENCES sale_order(order_id)
) ENGINE=InnoDB;
