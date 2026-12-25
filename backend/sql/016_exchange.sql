-- 同 SKU 补发。验收记录作为旧件隔离台账，不进入可售库存。
CREATE TABLE IF NOT EXISTS exchange_detail (
    refund_id CHAR(36) PRIMARY KEY,
    received_at TIMESTAMP(6) NULL,
    replacement_no VARCHAR(48) UNIQUE,
    shipped_at TIMESTAMP(6) NULL,
    completed_at TIMESTAMP(6) NULL,
    FOREIGN KEY(refund_id) REFERENCES refund_case(refund_id)
) ENGINE=InnoDB;
