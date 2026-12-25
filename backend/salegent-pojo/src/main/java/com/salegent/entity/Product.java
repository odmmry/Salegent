package com.salegent.entity;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import java.util.Map;

/** 商品配置。原始属性经过模板筛选后才能展示给用户。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class Product {

    private String skuId;
    private String spuId;
    private Map<String, String> attributes;
}
