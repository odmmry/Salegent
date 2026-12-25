package com.salegent.mapper.impl;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.dto.CatalogDefinitionDTO;
import com.salegent.entity.*;
import com.salegent.mapper.CatalogMapper;
import com.salegent.mapper.ProductMapper;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Repository;

import java.io.IOException;
import java.util.*;

/** 将关系表中的 JSON 规格还原为商城使用的领域数据，报价和库存始终单独查询。 */
@Repository
@Profile("mysql")
@RequiredArgsConstructor
public class MySqlProductMapper implements ProductMapper {

    private final CatalogMapper catalogMapper;
    private final ObjectMapper objectMapper;
    private final com.salegent.cache.CatalogCache cache;

    @Override
    public Content content() throws IOException {
        return cache.get(cache.enabled() ? catalogMapper.generation() : null, () -> ProductMapper.super.content());
    }

    @Override
    public Set<String> hiddenSkuIds() {
        return new HashSet<>(catalogMapper.listHiddenSkuIds());
    }

    @Override
    public CatalogDefinitionDTO getDefinition() throws IOException {
        Map<String, SpecTemplate> templates = new HashMap<>();
        for (Map<String, String> row : catalogMapper.listTemplates()) {
            List<SpecField> fields = objectMapper.readValue(row.get("fields"), new TypeReference<>() {});
            templates.put(row.get("template_id"), new SpecTemplate(fields));
        }

        List<ProductModel> models = new ArrayList<>();
        for (Map<String, String> row : catalogMapper.listModels()) {
            List<String> images = objectMapper.readValue(row.get("images"), new TypeReference<>() {});
            models.add(ProductModel.builder()
                    .id(row.get("spu_id"))
                    .contentVersion(Integer.parseInt(row.get("content_version")))
                    .category(row.get("category_id"))
                    .brand(row.get("brand"))
                    .name(row.get("name"))
                    .images(images)
                    .build());
        }
        return new CatalogDefinitionDTO(catalogMapper.listCategories(), templates, models);
    }

    @Override
    public List<Product> list() throws IOException {
        List<Product> products = new ArrayList<>();
        for (Map<String, String> row : catalogMapper.listProducts()) {
            Map<String, String> attributes = objectMapper.readValue(row.get("attributes"), new TypeReference<>() {});
            products.add(new Product(row.get("sku_id"), row.get("spu_id"), attributes));
        }
        return products;
    }

    @Override
    public Map<String, Offer> listOffers() {
        Map<String, Offer> offers = new HashMap<>();
        for (Map<String, Object> row : catalogMapper.listOffers()) {
            Offer offer = Offer.builder()
                    .priceFen((Integer) row.get("price_fen"))
                    .shippingFen((Integer) row.get("shipping_fen"))
                    .onHand((Integer) row.get("on_hand"))
                    .reserved((Integer) row.get("reserved"))
                    .build();
            offers.put((String) row.get("sku_id"), offer);
        }
        return offers;
    }
}
