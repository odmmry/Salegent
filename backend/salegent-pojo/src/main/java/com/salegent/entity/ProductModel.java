package com.salegent.entity;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import java.util.List;

/** 商品款式，多个 SKU 共享品牌和图片。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class ProductModel {

    private String id;
    private String name;
    private String brand;
    private String category;
    private List<String> images;
    private int contentVersion;
}
