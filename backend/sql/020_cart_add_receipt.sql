-- 每次顾客明确点击加购生成新编号，网络重试保留同一编号。无需保留旧购物车快照。
CREATE TABLE IF NOT EXISTS cart_add_receipt (
    customer_id BIGINT NOT NULL,
    request_id BINARY(16) NOT NULL,
    sku_id VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin NOT NULL,
    expected_unit_fen BIGINT NULL,
    expected_content_version INT NULL,
    replayed BOOLEAN NOT NULL DEFAULT FALSE,
    created_at BIGINT NOT NULL,
    PRIMARY KEY(customer_id, request_id),
    INDEX idx_cart_receipt_expiry(created_at),
    FOREIGN KEY(customer_id) REFERENCES customer(id)
) ENGINE=InnoDB;
