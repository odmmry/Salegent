package com.salegent.entity;

import lombok.AllArgsConstructor;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 与商品资料一起保存的本地图片。 */
@Data
@AllArgsConstructor
@NoArgsConstructor
public class ProductImage {
    private String imageId;
    private String mimeType;
    private byte[] content;
}
