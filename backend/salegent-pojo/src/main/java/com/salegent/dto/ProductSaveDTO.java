package com.salegent.dto;

import lombok.Data;
import java.util.List;
import java.util.Map;

/** 创建和编辑共用一份完整表单。已有配置的报价与库存由专门接口维护。 */
@Data
public class ProductSaveDTO {
    private String spuId;
    private String name;
    private String brand;
    private String category;
    private Integer contentVersion;
    private List<String> images;
    private List<Configuration> variants;

    @Data
    public static class Configuration {
        private String skuId;
        private Map<String, String> attributes;
        private String price;
        private String shipping;
        private String stock;
    }
}
