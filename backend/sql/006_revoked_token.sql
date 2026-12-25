-- 只记录提前退出的令牌编号，过期后可删除。时间用 Unix 秒表示。
CREATE TABLE IF NOT EXISTS revoked_customer_token (
    token_id CHAR(36) CHARACTER SET ascii PRIMARY KEY,
    expires_at BIGINT NOT NULL,
    INDEX idx_expiry (expires_at)
) ENGINE=InnoDB;
