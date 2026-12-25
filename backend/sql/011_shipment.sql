-- 一单一个包裹。开始拣货时建记录，交给快递时才生成单号并扣减实物库存。
CREATE TABLE IF NOT EXISTS shipment (
    order_id CHAR(36) PRIMARY KEY,
    tracking_no VARCHAR(40) UNIQUE,
    packing_at BIGINT NOT NULL,
    shipped_at BIGINT,
    transit_at BIGINT,
    delivered_at BIGINT,
    completed_at BIGINT,
    FOREIGN KEY(order_id) REFERENCES sale_order(order_id)
) ENGINE=InnoDB;
