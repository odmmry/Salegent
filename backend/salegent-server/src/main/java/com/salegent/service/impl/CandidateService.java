package com.salegent.service.impl;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.entity.*;
import com.salegent.dto.AttributeFilter;
import com.salegent.dto.ProductRankingDTO;
import org.springframework.transaction.annotation.Isolation;
import com.salegent.dto.AttributePredicate;
import com.salegent.mapper.CatalogMapper;
import com.salegent.vo.*;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Profile;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.util.*;

/** 按目录版本复用品类定义，价格、库存、上下架按页实时读取。沿用首页字段白名单，结束游标始终取自排序前的数据库结果。 */
@Profile("mysql")
@Service
@RequiredArgsConstructor
public class CandidateService {
    private final CatalogMapper catalog;
    private final ObjectMapper json;

    public record FieldSchema(String key, String label, String unit, String dataType,
                              List<String> options, List<String> operators) {}
    public record CategorySchema(String id, String label, List<String> brands, List<FieldSchema> fields) {}

    @Value("${salegent.candidate.metadata.cache:true}")
    private boolean cacheMetadata;
    private volatile Metadata last;
    private final Object refresh = new Object();

    // 查询与版本读取在同一 MySQL 只读事务。缓存只保留一个版本，不保存 SKU 或用户条件。
    private record Metadata(String version, List<Category> categories, Map<String, SpecTemplate> templates) {
        List<Category> publicCategories() {
            return categories.stream().map(c -> new Category(c.getId(), c.getLabel(), c.getTemplate())).toList();
        }
    }

    private Metadata load(String version) {
        var categories = List.copyOf(catalog.listCategories());
        return new Metadata(version, categories, Map.copyOf(byCategory(categories)));
    }

    private Metadata metadata() {
        // 避免把外层写事务中尚未提交的定义发布给其他请求。
        if (!cacheMetadata || !TransactionSynchronizationManager.isCurrentTransactionReadOnly()) {
            return load(null);
        }
        String version = catalog.generation();
        if (version == null) return load(null);
        Metadata entry = last;
        if (entry != null && version.equals(entry.version())) return entry;
        synchronized (refresh) {
            entry = last;
            if (entry == null || !version.equals(entry.version())) {
                entry = load(version);
                last = entry;
            }
            return entry;
        }
    }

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
        var metadata = metadata();
        var categories = metadata.categories();
        var lookup = metadata.templates();
        // 品牌由在架款式提供。按品类批量读取，避免模型猜品牌的目录拼写。
        Map<String, List<String>> brands = new HashMap<>();
        for (var row : catalog.listListedBrands()) {
            brands.computeIfAbsent(row.get("category_id"), key -> new ArrayList<>()).add(row.get("brand"));
        }
        return categories.stream().map(c -> new CategorySchema(c.getId(),c.getLabel(),
                brands.getOrDefault(c.getId(), List.of()),
                lookup.get(c.getId()).getFields().stream().filter(SpecField::isFilterable)
                .map(f -> new FieldSchema(f.getKey(), f.getLabel(), "CAPACITY".equals(f.getDataType()) ? "GB" : f.getUnit(), f.getDataType(), List.copyOf(f.getOptions()), f.operators()))
                .toList())).toList();
    }

    @Transactional(readOnly = true)
    public CandidatePageVO page(String after, String category, Long budget, List<String> ids, List<AttributeFilter> filters, String brand) {
        var metadata = metadata();
        var byCategory = metadata.templates();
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
        return new CandidatePageVO(metadata.publicCategories(), hydrate(rows, byCategory), next);
    }

    /** 先流式选出组代表，再在相同的一致性快照中取完整商品，游标关闭前不发起其他查询。 */
    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ, timeout = 5)
    public ProductRankingVO rank(ProductRankingDTO query) {
        var metadata = metadata();
        var template = metadata.templates().get(query.category());
        var filters = AttributeRules.resolve(template, query.filters());
        var ranking = new CatalogRanking(template, query);
        try (var rows = catalog.rankingRows(query.category(), query.budgetFen(), filters,
                query.brand(), ranking.paths())) {
            for (var row : rows) {
                ranking.accept((String)row.get("sku_id"), (String)row.get("spu_id"), (String)row.get("brand"),
                        ((Number)row.get("amount")).longValue(),
                        json.readValue((String)row.get("projected"), String[].class));
            }
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        var ids = ranking.skus();
        List<ProductVO> groups = List.of();
        if (!ids.isEmpty()) {
            var rows = catalog.candidates(null, query.category(), query.budgetFen(), ids, filters, query.brand());
            if (rows.size() != ids.size()) throw new IllegalStateException("排名配置未能完整读取");
            groups = hydrate(rows, metadata.templates());
        }
        return new ProductRankingVO(metadata.publicCategories(), groups, ids, ranking.matched(), ranking.comparable());
    }

    private List<ProductVO> hydrate(List<Map<String, Object>> rows, Map<String, SpecTemplate> byCategory) {
        Map<String, ProductVO> groups = new LinkedHashMap<>();
        try {
            for (var row : rows) {
                String model = (String) row.get("spu_id");
                String kind = (String) row.get("category_id");
                var group = groups.computeIfAbsent(model, key -> new ProductVO(ProductModel.builder()
                        .id(key).category(kind).name((String)row.get("name")).brand((String)row.get("brand"))
                        .contentVersion(number(row, "content_version"))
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
        return List.copyOf(groups.values());
    }

    private int number(Map<String,Object> row, String key) {
        return ((Number)row.get(key)).intValue();
    }
}
