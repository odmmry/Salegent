-- 同时支持新库与已有样本库。每次 ALTER 原子地添加状态和独立版本号。
SET @ddl = IF(EXISTS(SELECT 1 FROM information_schema.columns
    WHERE table_schema = DATABASE() AND table_name = 'product' AND column_name = 'listing_version'),
    'DO 0', 'ALTER TABLE product ADD COLUMN status TINYINT NOT NULL DEFAULT 1 CHECK (status IN (0,1)),
    ADD COLUMN listing_version INT NOT NULL DEFAULT 1 CHECK (listing_version > 0)');
PREPARE migration FROM @ddl;
EXECUTE migration;
DEALLOCATE PREPARE migration;

SET @ddl = IF(EXISTS(SELECT 1 FROM information_schema.columns
    WHERE table_schema = DATABASE() AND table_name = 'product_sku' AND column_name = 'listing_version'),
    'DO 0', 'ALTER TABLE product_sku ADD COLUMN status TINYINT NOT NULL DEFAULT 1 CHECK (status IN (0,1)),
    ADD COLUMN listing_version INT NOT NULL DEFAULT 1 CHECK (listing_version > 0)');
PREPARE migration FROM @ddl;
EXECUTE migration;
DEALLOCATE PREPARE migration;

CREATE TABLE IF NOT EXISTS listing_history (
    target_type ENUM('SPU','SKU') NOT NULL,
    target_id VARCHAR(64) NOT NULL,
    listing_version INT NOT NULL,
    old_status TINYINT NOT NULL,
    new_status TINYINT NOT NULL,
    changed_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    PRIMARY KEY (target_type, target_id, listing_version),
    CHECK (old_status IN (0,1) AND new_status IN (0,1) AND old_status <> new_status)
) ENGINE=InnoDB;
