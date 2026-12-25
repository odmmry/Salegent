-- 购物车只存购买意愿，价格和库存由商品目录提供。
CREATE TABLE IF NOT EXISTS cart_item (
    customer_id BIGINT NOT NULL,
    sku_id VARCHAR(64) NOT NULL,
    quantity INT NOT NULL CHECK (quantity > 0),
    added_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY(customer_id, sku_id),
    FOREIGN KEY(customer_id) REFERENCES customer(id),
    FOREIGN KEY(sku_id) REFERENCES product_sku(sku_id)
) ENGINE=InnoDB;
