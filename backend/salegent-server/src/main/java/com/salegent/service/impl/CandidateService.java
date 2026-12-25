package com.salegent.service.impl;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.entity.*;
import com.salegent.dto.AttributeFilter;
import com.salegent.dto.AttributePredicate;
import com.salegent.mapper.CatalogMapper;
import com.salegent.vo.*;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.util.*;

/** 价格、库存、模板按页读取。沿用首页字段白名单，结束游标始终取自排序前的数据库结果。 */
@Profile("mysql")
@Service
@RequiredArgsConstructor
public class CandidateService {
    private final CatalogMapper catalog;
    private final ObjectMapper json;

    public record FieldSchema(String key, String label, String unit, String dataType,
                              List<String> options, List<String> operators) {}
    public record CategorySchema(String id, String label, List<String> brands, List<FieldSchema> fields) {}

    private Map<String, SpecTemplate> byCategory(List<Category> categories) {
        Map<String, SpecTemplate> templates = new HashMap<>();
        Map<String, SpecTemplate> result = new HashMap<>();
        try {
            for (var t : catalog.listTemplates()) {
                templates.put(t.get("template_id"), new SpecTemplate(json.readValue(t.get("fields"), new TypeReference<>() {})));
            }
            for (Category c : categories) result.put(c.getId(), Objects.requireNonNull(templates.get(c.getTemplate())));
            return result;
        } catch (IOException ex) {
            throw new UncheckedIOException(ex);
        }
    }

    @Transactional(readOnly = true)
    public List<CategorySchema> schemas() {
        var categories = catalog.listCategories();
        var lookup = byCategory(categories);
        // 品牌由在架款式提供。按品类批量读取，避免模型猜品牌的目录拼写。
        Map<String, List<String>> brands = new HashMap<>();
        for (var row : catalog.listListedBrands()) {
            brands.computeIfAbsent(row.get("category_id"), key -> new ArrayList<>()).add(row.get("brand"));
        }
        return categories.stream().map(c -> new CategorySchema(c.getId(),c.getLabel(),
                brands.getOrDefault(c.getId(), List.of()),
                lookup.get(c.getId()).getFields().stream().filter(SpecField::isFilterable)
                .map(f -> new FieldSchema(f.getKey(), f.getLabel(), "CAPACITY".equals(f.getDataType()) ? "GB" : f.getUnit(), f.getDataType(), f.getOptions(), f.operators()))
                .toList())).toList();
    }

    @Transactional(readOnly = true)
    public CandidatePageVO page(String after, String category, Long budget, List<String> ids, List<AttributeFilter> filters, String brand) {
        var categories = catalog.listCategories();
        var byCategory = byCategory(categories);
        var conditions = filters!=null && filters.isEmpty() ? List.<AttributePredicate>of()
                : AttributeRules.resolve(byCategory.get(category), filters);
        var rows = catalog.candidates(after, category, budget, ids, conditions, brand);
        String next = null;
        if (rows.size() > 128) {
            rows.remove(128);
            next = (String) rows.get(127).get("sku_id");
        }
        rows.sort(Comparator.comparingInt((Map<String,Object> row) -> number(row,"model_rank"))
                .thenComparing(row -> (String)row.get("spu_id"))
                .thenComparingInt(row -> number(row,"variant_rank")));
        Map<String, ProductVO> groups = new LinkedHashMap<>();
        try {
            for (var row : rows) {
                String model = (String) row.get("spu_id");
                String kind = (String) row.get("category_id");
                var group = groups.computeIfAbsent(model, key -> new ProductVO(ProductModel.builder()
                        .id(key).category(kind).name((String)row.get("name")).brand((String)row.get("brand"))
                        .build(), new ArrayList<>()));
                Product p = new Product((String)row.get("sku_id"), model,
                        json.readValue((String)row.get("attributes"), new TypeReference<>() {}));
                Offer offer = new Offer(number(row,"price_fen"), number(row,"shipping_fen"),
                        number(row,"on_hand"), number(row,"reserved"));
                group.getVariants().add(ProductServiceImpl.buildVariant(p, offer, byCategory.get(kind)));
            }
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        return new CandidatePageVO(categories, List.copyOf(groups.values()), next);
    }

    private int number(Map<String,Object> row, String key) {
        return ((Number)row.get(key)).intValue();
    }
}
