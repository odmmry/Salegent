package com.salegent.vo;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import com.salegent.entity.ProductModel;
import java.util.List;

/** 一款商品及其可选配置。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class ProductVO {

    private ProductModel model;
    private List<VariantVO> variants;
}
