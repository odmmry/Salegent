package com.salegent.vo;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 电脑列表。含运费价格以分为单位，重量以克为单位。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class ComputerVO {

    private String skuId;
    private String family;
    private String form;
    private String os;
    private String cpu;
    private String gpu;
    private int ramGb;
    private String ssd;
    private int weightG;
    private long totalFen;
    private int available;
}
