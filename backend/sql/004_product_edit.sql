-- 资料版本与上下架、报价版本相互独立，编辑名称不覆盖同时进行的改价。
SET @ddl = IF(EXISTS(SELECT 1 FROM information_schema.columns
    WHERE table_schema = DATABASE() AND table_name = 'product' AND column_name = 'content_version'),
    'DO 0', 'ALTER TABLE product ADD COLUMN content_version INT NOT NULL DEFAULT 1 CHECK (content_version > 0)');
PREPARE migration FROM @ddl;
EXECUTE migration;
DEALLOCATE PREPARE migration;

-- 本地演示的商品图与资料一起提交。图片地址只引用服务端生成的标识。
CREATE TABLE IF NOT EXISTS product_image (
    image_id CHAR(36) PRIMARY KEY,
    mime_type VARCHAR(32) NOT NULL,
    content MEDIUMBLOB NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;
