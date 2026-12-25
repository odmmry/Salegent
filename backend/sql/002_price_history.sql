-- 每次成功改价产生一个新版本。历史记录随改价事务一同提交。
CREATE TABLE IF NOT EXISTS price_history (
    sku_id VARCHAR(64) NOT NULL,
    quote_version INT NOT NULL,
    old_price_fen INT NOT NULL,
    new_price_fen INT NOT NULL,
    changed_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    PRIMARY KEY (sku_id, quote_version),
    FOREIGN KEY (sku_id) REFERENCES sku_price(sku_id),
    CHECK (old_price_fen >= 0 AND new_price_fen > 0 AND new_price_fen <> old_price_fen)
) ENGINE=InnoDB;
