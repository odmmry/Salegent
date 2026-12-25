-- spec_template 仍是类型主表。旧 fields 仅作为升级时的输入，运行期一律读取关联表。
CREATE TABLE IF NOT EXISTS attribute_definition (
    code VARCHAR(48) PRIMARY KEY,
    label VARCHAR(40) NOT NULL,
    data_type ENUM('STRING','NUMBER','INTEGER','BOOLEAN','ENUM') NOT NULL,
    unit VARCHAR(16) NOT NULL DEFAULT '',
    options_json JSON NOT NULL,
    CHECK (JSON_TYPE(options_json) = 'ARRAY')
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS product_type_attribute (
    type_id VARCHAR(48) NOT NULL,
    attribute_code VARCHAR(48) NOT NULL,
    is_required BOOLEAN NOT NULL,
    filterable BOOLEAN NOT NULL,
    sort_order SMALLINT UNSIGNED NOT NULL,
    PRIMARY KEY(type_id, attribute_code),
    FOREIGN KEY(type_id) REFERENCES spec_template(template_id),
    FOREIGN KEY(attribute_code) REFERENCES attribute_definition(code)
) ENGINE=InnoDB;

-- 仅迁移旧电脑目录。已有的同名字段、显示顺序和发布状态保留。
START TRANSACTION;
SET @upgrade_specs = EXISTS(SELECT 1 FROM category WHERE template_id='computer' AND category_id IN ('laptop','desktop'));
INSERT INTO spec_template(template_id, fields)
    SELECT category_id, JSON_ARRAY() FROM category
    WHERE template_id='computer' AND category_id IN ('laptop','desktop');

INSERT INTO attribute_definition(code,label,data_type,unit,options_json)
    SELECT f.code,f.label,IF(f.code IN ('ram_gb','gpu_boost_w','weight_g'),'INTEGER','STRING'),f.unit,JSON_ARRAY()
    FROM spec_template t, JSON_TABLE(t.fields, '$[*]' COLUMNS(
        code VARCHAR(48) PATH '$.key', label VARCHAR(40) PATH '$.label', unit VARCHAR(16) PATH '$.unit'
    )) f WHERE t.template_id='computer' AND @upgrade_specs;
INSERT INTO product_type_attribute
    SELECT c.category_id, f.code, f.code NOT IN ('gpu_boost_w','manufacturer_ref'),
           f.can_filter OR f.code IN ('weight_g','cpu','gpu'), f.pos
    FROM category c JOIN spec_template t ON c.template_id=t.template_id,
        JSON_TABLE(t.fields, '$[*]' COLUMNS(pos FOR ORDINALITY, code VARCHAR(48) PATH '$.key',
           can_filter INT PATH '$.filterable')) f
    WHERE c.template_id='computer' AND c.category_id IN ('laptop','desktop');

INSERT INTO attribute_definition(code,label,data_type,unit,options_json)
    SELECT 'screen_size','屏幕尺寸','NUMBER','英寸',JSON_ARRAY() WHERE @upgrade_specs
    UNION ALL SELECT 'power_w','电源功率','INTEGER','W',JSON_ARRAY() WHERE @upgrade_specs;
INSERT INTO product_type_attribute
    SELECT category_id, IF(category_id='laptop','screen_size','power_w'),0,1,100
    FROM category WHERE template_id='computer' AND category_id IN ('laptop','desktop');
UPDATE category SET template_id=category_id WHERE template_id='computer' AND category_id IN ('laptop','desktop');
UPDATE catalog_generation SET generation=UUID() WHERE id=1 AND @upgrade_specs;
COMMIT;

-- 目录与购物车共享有序的字段列表。窗口显式指定整个分区，避免只得到第一个字段。
CREATE OR REPLACE SQL SECURITY INVOKER VIEW product_type_fields AS
SELECT template_id,fields FROM (
    SELECT t.template_id, JSON_ARRAYAGG(JSON_OBJECT(
        'key',d.code,'label',d.label,'unit',d.unit,'dataType',d.data_type,
        'options',d.options_json,'required',a.is_required,'filterable',a.filterable
    )) OVER (PARTITION BY t.template_id ORDER BY a.sort_order,d.code
        ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS fields,
        ROW_NUMBER() OVER (PARTITION BY t.template_id ORDER BY a.sort_order,d.code) AS rn
    FROM spec_template t JOIN product_type_attribute a ON a.type_id=t.template_id
    JOIN attribute_definition d ON d.code=a.attribute_code
) grouped WHERE rn=1;
