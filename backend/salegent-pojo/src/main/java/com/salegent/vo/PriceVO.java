package com.salegent.vo;

import lombok.Data;

/** 管理端分别展示商品售价与运费，避免误把含运费价写回售价。 */
@Data
public class PriceVO {
    private String skuId;
    private String spuId;
    private int spuStatus;
    private int skuStatus;
    private int spuVersion;
    private int skuVersion;
    private String name;
    private String brand;
    private int priceFen;
    private int shippingFen;
    private int quoteVersion;
    private int available;
}
