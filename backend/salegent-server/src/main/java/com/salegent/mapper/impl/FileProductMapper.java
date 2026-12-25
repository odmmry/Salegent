package com.salegent.mapper.impl;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.dto.CatalogDefinitionDTO;
import com.salegent.entity.Offer;
import com.salegent.entity.Product;
import com.salegent.mapper.ProductMapper;
import com.salegent.utils.CsvUtils;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Repository;
import org.springframework.context.annotation.Profile;

import java.io.IOException;
import java.nio.file.Path;
import java.util.*;

import static com.salegent.utils.FieldUtils.number;

/** 从演示目录读取商品资料和报价，采购成本不进入商城。 */
@Repository
@Profile("!mysql")
public class FileProductMapper implements ProductMapper {

    private final Path directory;
    private final ObjectMapper objectMapper;

    public FileProductMapper(@Value("${catalog.dir}") Path directory, ObjectMapper objectMapper) {
        this.directory = directory;
        this.objectMapper = objectMapper;
    }

    @Override
    public CatalogDefinitionDTO getDefinition() throws IOException {
        return objectMapper.readValue(directory.resolve("store.json").toFile(), CatalogDefinitionDTO.class);
    }

    @Override
    public List<Product> list() throws IOException {
        List<Product> products = new ArrayList<>();
        Map<String, Map<String, String>> rows = CsvUtils.read(directory.resolve("catalog.csv"), "sku_id");
        for (Map<String, String> row : rows.values()) {
            Product product = Product.builder()
                    .skuId(row.get("sku_id"))
                    .spuId(row.get("spu_id"))
                    .attributes(Map.copyOf(row))
                    .build();
            products.add(product);
        }
        return products;
    }

    @Override
    public Map<String, Offer> listOffers() throws IOException {
        Map<String, Offer> offers = new HashMap<>();
        Map<String, Map<String, String>> rows = CsvUtils.read(directory.resolve("offers.csv"), "sku_id");
        for (Map<String, String> row : rows.values()) {
            Offer offer = Offer.builder()
                    .priceFen(number(row, "price_fen"))
                    .shippingFen(number(row, "shipping_fen"))
                    .onHand(number(row, "on_hand"))
                    .reserved(number(row, "reserved"))
                    .build();
            offers.put(row.get("sku_id"), offer);
        }
        return offers;
    }
}
