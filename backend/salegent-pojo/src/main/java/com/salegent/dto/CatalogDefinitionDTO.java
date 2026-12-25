package com.salegent.dto;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import com.salegent.entity.Category;
import com.salegent.entity.SpecTemplate;
import com.salegent.entity.ProductModel;
import java.util.List;
import java.util.Map;

/** 商品目录文件中的品类、模板和款式定义。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class CatalogDefinitionDTO {

    private List<Category> categories;
    private Map<String, SpecTemplate> templates;
    private List<ProductModel> models;
}
