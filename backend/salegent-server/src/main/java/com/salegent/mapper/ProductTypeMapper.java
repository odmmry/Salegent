package com.salegent.mapper;

import com.salegent.dto.ProductTypeDTO;
import org.apache.ibatis.annotations.*;

/** 类型主表沿用 spec_template，新增品类时独立配置一组属性。 */
@Mapper
public interface ProductTypeMapper {
    @Insert("INSERT INTO spec_template(template_id,fields) VALUES(#{id},JSON_ARRAY())")
    void addType(String id);

    @Insert("INSERT INTO category(category_id,name,template_id,sort_order) VALUES(#{id},#{label},#{id},100)")
    void addCategory(ProductTypeDTO type);

    @Insert("""
        INSERT INTO attribute_definition(code,label,data_type,unit,options_json)
        VALUES(#{field.key},#{field.label},#{field.dataType},COALESCE(#{field.unit},''),#{options})
        """)
    void define(@Param("field") ProductTypeDTO.Field field, @Param("options") String options);

    @Insert("""
        INSERT INTO product_type_attribute(type_id,attribute_code,is_required,filterable,sort_order)
        VALUES(#{id},#{field.key},#{field.required},#{field.filterable},#{position})
        """)
    void link(@Param("id") String id, @Param("field") ProductTypeDTO.Field field, @Param("position") int position);
}
