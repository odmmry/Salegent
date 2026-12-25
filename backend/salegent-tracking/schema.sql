-- 一个运单各保留一次运输和签收里程碑。待同步标志与更新在同一个事务落库。
CREATE TABLE IF NOT EXISTS carrier_track (
    tracking_no CHAR(36) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    shipped_at BIGINT NOT NULL,
    transit_at BIGINT,
    delivered_at BIGINT,
    revision INT NOT NULL DEFAULT 0,
    pending BOOLEAN NOT NULL DEFAULT TRUE,
    INDEX pending_batch (pending, tracking_no),
    CHECK (transit_at >= shipped_at AND delivered_at >= shipped_at AND transit_at <= delivered_at)
) ENGINE=InnoDB;
