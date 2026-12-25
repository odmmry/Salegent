package com.salegent.mapper;

import com.salegent.dto.CatalogDefinitionDTO;
import com.salegent.entity.Offer;
import com.salegent.entity.Product;

import java.io.IOException;
import java.util.List;
import java.util.Set;
import java.util.Map;

/** 文件样本与 MySQL 目录共用读取契约。 */
public interface ProductMapper {

    record Content(CatalogDefinitionDTO definition, List<Product> products) {}

    default Content content() throws IOException {
        return new Content(getDefinition(), list());
    }

    /** 文件样本没有上下架字段，默认全部上架。 */
    default Set<String> hiddenSkuIds() {
        return Set.of();
    }

    /** 读取品类、规格模板和款式。 */
    CatalogDefinitionDTO getDefinition() throws IOException;

    /** 查询所有商品配置，保留录入顺序。 */
    List<Product> list() throws IOException;

    /** 按 SKU 索引报价和库存。 */
    Map<String, Offer> listOffers() throws IOException;
}
