-- 同一订单复用同一份扣款核查记录，重试不会重复派单。
CREATE TABLE IF NOT EXISTS payment_inquiry (
    ticket_id CHAR(36) PRIMARY KEY,
    order_id CHAR(36) NOT NULL UNIQUE,
    snapshot JSON NOT NULL,
    created_at BIGINT NOT NULL,
    reply VARCHAR(400),
    replied_at BIGINT,
    employee_id BIGINT,
    FOREIGN KEY(order_id) REFERENCES sale_order(order_id)
) ENGINE=InnoDB;
