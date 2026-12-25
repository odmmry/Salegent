package com.salegent.vo;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import java.util.Map;

/** 单个可选配置的公开参数、含运费价格和可售库存。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class VariantVO {

    private String skuId;
    private Map<String, String> attributes;
    private long totalFen;
    private int available;
}
