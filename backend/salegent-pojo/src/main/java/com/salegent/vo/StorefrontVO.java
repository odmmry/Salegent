package com.salegent.vo;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import com.salegent.entity.Category;
import com.salegent.entity.SpecTemplate;
import java.util.List;
import java.util.Map;

/** 商城首页展示数据，保留目录中的款式顺序。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class StorefrontVO {

    private List<Category> categories;
    private Map<String, SpecTemplate> templates;
    private List<ProductVO> groups;
}
