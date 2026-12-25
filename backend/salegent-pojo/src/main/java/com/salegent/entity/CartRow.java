package com.salegent.entity;

import lombok.Data;

/** 购物车关联当前目录后的内部结果，原始规格须经过模板筛选。 */
@Data
public class CartRow {
    private String skuId;
    private String name;
    private String image;
    private String attributes;
    private String fields;
    private boolean listed;
    private int available;
    private int quantity;
    private long unitFen;
}
