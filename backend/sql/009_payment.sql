-- 同一订单可有多次明确失败的尝试，但最多只能有一笔核实成功的收款。
CREATE TABLE IF NOT EXISTS payment_attempt (
    payment_id CHAR(36) PRIMARY KEY,
    order_id CHAR(36) NOT NULL,
    request_id CHAR(36) NOT NULL,
    amount_fen BIGINT NOT NULL CHECK(amount_fen > 0),
    currency CHAR(3) NOT NULL DEFAULT 'CNY',
    status VARCHAR(24) NOT NULL,
    transaction_id CHAR(36) UNIQUE,
    created_at BIGINT NOT NULL,
    check_at BIGINT NOT NULL,
    paid_order CHAR(36) GENERATED ALWAYS AS (IF(status='SUCCESS',order_id,NULL)) STORED UNIQUE,
    UNIQUE(order_id,request_id),
    INDEX idx_due(status,check_at),
    FOREIGN KEY(order_id) REFERENCES sale_order(order_id)
) ENGINE=InnoDB;

-- 平台按商户支付单号受理，交易号由模拟平台生成。通知丢失不会改变实际结果。
CREATE TABLE IF NOT EXISTS mock_payment (
    payment_id CHAR(36) PRIMARY KEY,
    order_id CHAR(36) NOT NULL,
    amount_fen BIGINT NOT NULL,
    currency CHAR(3) NOT NULL DEFAULT 'CNY',
    scenario VARCHAR(24) NOT NULL,
    status VARCHAR(24) NOT NULL,
    settle_at BIGINT NOT NULL,
    transaction_id CHAR(36) UNIQUE,
    INDEX idx_settle(status,settle_at)
) ENGINE=InnoDB;
