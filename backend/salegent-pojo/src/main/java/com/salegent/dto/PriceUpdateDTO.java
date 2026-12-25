package com.salegent.dto;

import lombok.Data;

/** 金额以元的十进制文本传入，版本来自打开编辑框时的报价。 */
@Data
public class PriceUpdateDTO {
    private String price;
    private String quoteVersion;
}
