-- 保留 SKU 原始展示值，比较时按十进制 GB 处理。仅追加枚举，已有类型序号不变。
SET @ddl = IF(EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema=DATABASE()
    AND table_name='attribute_definition' AND column_name='data_type' AND column_type NOT LIKE '%CAPACITY%'),
    'ALTER TABLE attribute_definition MODIFY data_type ENUM(''STRING'',''NUMBER'',''INTEGER'',''BOOLEAN'',''ENUM'',''CAPACITY'') NOT NULL', 'DO 0');
PREPARE extend_type FROM @ddl;
EXECUTE extend_type;
DEALLOCATE PREPARE extend_type;

START TRANSACTION;
UPDATE attribute_definition SET data_type='CAPACITY'
WHERE code='ssd_label' AND data_type='STRING' AND unit='';
SET @changed=ROW_COUNT();
UPDATE catalog_generation SET generation=UUID() WHERE id=1 AND @changed>0;
COMMIT;
