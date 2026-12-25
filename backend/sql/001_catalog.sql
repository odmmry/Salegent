-- 商品目录第一版。只创建缺失的表，重复启动不重置业务数据。
CREATE TABLE IF NOT EXISTS spec_template (
    template_id VARCHAR(48) PRIMARY KEY,
    fields JSON NOT NULL COMMENT '展示字段、单位和可筛选标记',
    CHECK (JSON_TYPE(fields) = 'ARRAY')
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS category (
    category_id VARCHAR(48) PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    template_id VARCHAR(48) NOT NULL,
    sort_order INT UNSIGNED NOT NULL,
    FOREIGN KEY (template_id) REFERENCES spec_template(template_id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS product (
    spu_id VARCHAR(64) PRIMARY KEY COMMENT '商品款式编号',
    category_id VARCHAR(48) NOT NULL,
    brand VARCHAR(100) NOT NULL,
    name VARCHAR(200) NOT NULL,
    images JSON NOT NULL,
    sort_order INT UNSIGNED NOT NULL,
    FOREIGN KEY (category_id) REFERENCES category(category_id),
    CHECK (JSON_TYPE(images) = 'ARRAY')
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS product_sku (
    sku_id VARCHAR(64) PRIMARY KEY COMMENT '可独立报价和备货的配置',
    spu_id VARCHAR(64) NOT NULL,
    attributes JSON NOT NULL COMMENT '原始规格，按品类模板选择公开字段',
    sort_order INT UNSIGNED NOT NULL,
    FOREIGN KEY (spu_id) REFERENCES product(spu_id),
    CHECK (JSON_TYPE(attributes) = 'OBJECT')
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS sku_price (
    sku_id VARCHAR(64) PRIMARY KEY,
    price_fen INT NOT NULL COMMENT '商品价格，单位分',
    shipping_fen INT NOT NULL COMMENT '运费，单位分',
    quote_version INT NOT NULL COMMENT '报价版本',
    FOREIGN KEY (sku_id) REFERENCES product_sku(sku_id),
    CHECK (price_fen >= 0 AND shipping_fen >= 0 AND quote_version > 0)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS inventory (
    sku_id VARCHAR(64) PRIMARY KEY,
    on_hand INT NOT NULL COMMENT '在库数量',
    reserved INT NOT NULL COMMENT '已预占数量',
    FOREIGN KEY (sku_id) REFERENCES product_sku(sku_id),
    CHECK (reserved >= 0 AND on_hand >= reserved)
) ENGINE=InnoDB;
