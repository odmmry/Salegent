-- 售后单号兼作网关退款幂等键。未驳回的申请占用可退额度。
CREATE TABLE IF NOT EXISTS refund_case (
    refund_id CHAR(36) PRIMARY KEY,
    order_id CHAR(36) NOT NULL,
    payment_id CHAR(36) NOT NULL,
    request_id CHAR(36) NOT NULL,
    sku_id VARCHAR(100),
    quantity INT NOT NULL,
    reason VARCHAR(200) NOT NULL,
    amount_fen BIGINT NOT NULL CHECK(amount_fen > 0),
    status VARCHAR(24) NOT NULL,
    return_no VARCHAR(48) UNIQUE,
    receipt CHAR(36) UNIQUE,
    created_at TIMESTAMP(6) DEFAULT CURRENT_TIMESTAMP(6),
    check_at BIGINT NOT NULL DEFAULT 0,
    UNIQUE(order_id,request_id),
    INDEX idx_refund_due(status,check_at),
    FOREIGN KEY(order_id) REFERENCES sale_order(order_id),
    FOREIGN KEY(payment_id) REFERENCES payment_attempt(payment_id)
) ENGINE=InnoDB;
