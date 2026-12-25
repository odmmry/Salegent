-- 记录顾客实际看到的商品和含运费报价，确认后永久保留对应快照。
CREATE TABLE IF NOT EXISTS checkout_proposal (
    proposal_id CHAR(36) PRIMARY KEY,
    customer_id BIGINT NOT NULL,
    items JSON NOT NULL,
    total_fen BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    FOREIGN KEY(customer_id) REFERENCES customer(id),
    INDEX idx_proposal_expiry(expires_at)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS sale_order (
    order_id CHAR(36) PRIMARY KEY,
    proposal_id CHAR(36) NOT NULL UNIQUE,
    status VARCHAR(30) NOT NULL,
    created_at BIGINT NOT NULL,
    deadline BIGINT NOT NULL,
    close_reason VARCHAR(24),
    FOREIGN KEY(proposal_id) REFERENCES checkout_proposal(proposal_id),
    INDEX idx_order_timeout(status,deadline)
) ENGINE=InnoDB;
