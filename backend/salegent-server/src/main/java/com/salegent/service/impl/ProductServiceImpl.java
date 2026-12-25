package com.salegent.service.impl;

import com.salegent.dto.CatalogDefinitionDTO;
import com.salegent.entity.*;
import com.salegent.exception.ProductNotFoundException;
import com.salegent.mapper.ProductMapper;
import com.salegent.service.ProductService;
import com.salegent.vo.*;
import jakarta.annotation.PostConstruct;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Service;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.annotation.Isolation;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.util.*;
import java.util.function.Function;

import static com.salegent.utils.FieldUtils.number;

/** 商品业务实现。文件模式复用启动快照，数据库模式在一次只读事务中读取目录。 */
@Service
@Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
@RequiredArgsConstructor
public class ProductServiceImpl implements ProductService {

    private final ProductMapper productMapper;
    @Value("${catalog.live:false}")
    private boolean live;
    private Snapshot fileSnapshot;

    /** 每次查询独立组装，避免并发请求共享可变的中间结果。 */
    private record Snapshot(StorefrontVO storefront, Map<String, ComputerVO> computers) {}

    @PostConstruct
    public void loadCatalog() throws IOException {
        if (!live) {
            fileSnapshot = buildSnapshot(false);
        }
    }

    private Snapshot snapshot() {
        if (!live) {
            return fileSnapshot;
        }
        try {
            return buildSnapshot(false);
        } catch (IOException ex) {
            throw new UncheckedIOException("无法读取商品规格", ex);
        }
    }

    /** 校验品类与报价的关联，避免返回不完整的商品数据。 */
    private Snapshot buildSnapshot(boolean includeHidden) throws IOException {
        Set<String> hidden = includeHidden ? Set.of() : productMapper.hiddenSkuIds();
        Map<String, ComputerVO> computers = new TreeMap<>();
        var content = productMapper.content();
        CatalogDefinitionDTO definition = content.definition();
        Map<String, Category> categories = index(definition.getCategories(), Category::getId);
        Map<String, ProductModel> models = index(definition.getModels(), ProductModel::getId);
        for (Category category : categories.values()) {
            SpecTemplate template = require(definition.getTemplates(), category.getTemplate());
            index(template.getFields(), SpecField::getKey);
        }

        // 每个 SKU 必须匹配唯一报价，同一款式下的配置放入同一组。
        Map<String, Offer> offers = new HashMap<>(productMapper.listOffers());
        Map<String, List<VariantVO>> variants = new HashMap<>();
        List<Product> products = content.products();
        for (Product product : products) {
            ProductModel model = require(models, product.getSpuId());
            Category category = require(categories, model.getCategory());
            SpecTemplate template = definition.getTemplates().get(category.getTemplate());
            Offer offer = require(offers, product.getSkuId());
            offers.remove(product.getSkuId());

            // 缺货配置仍可浏览，只有停售配置从消费者目录中移除。
            if (hidden.contains(product.getSkuId())) {
                continue;
            }
            VariantVO variant = buildVariant(product, offer, template);
            variants.computeIfAbsent(model.getId(), key -> new ArrayList<>()).add(variant);
            if (Set.of("computer", "laptop", "desktop").contains(category.getTemplate())) {
                computers.put(product.getSkuId(), buildComputer(product, variant));
            }
        }
        if (!offers.isEmpty()) {
            throw new IllegalArgumentException("未知商品报价 " + offers.keySet());
        }

        List<ProductVO> groups = new ArrayList<>();
        for (ProductModel model : definition.getModels()) {
            List<VariantVO> visible = variants.get(model.getId());
            if (visible != null) {
                groups.add(new ProductVO(model, List.copyOf(visible)));
            }
        }
        StorefrontVO storefront = new StorefrontVO(definition.getCategories(), definition.getTemplates(), groups);
        return new Snapshot(storefront, computers);
    }

    @Override
    public StorefrontVO getAdminCatalog() {
        try {
            return buildSnapshot(true).storefront();
        } catch (IOException ex) {
            throw new UncheckedIOException("无法读取管理端目录", ex);
        }
    }

    @Override
    public StorefrontVO getStorefront() {
        return snapshot().storefront();
    }

    @Override
    public List<ComputerVO> listComputers() {
        return List.copyOf(snapshot().computers().values());
    }

    @Override
    public ComputerVO getComputerById(String skuId) {
        ComputerVO computer = snapshot().computers().get(skuId);
        if (computer == null) {
            throw new ProductNotFoundException("未找到对应的电脑配置");
        }
        return computer;
    }

    /** 计算含运费价格和可售库存，仅输出模板允许公开的属性。 */
    static VariantVO buildVariant(Product product, Offer offer, SpecTemplate template) {
        int available = offer.getOnHand() - offer.getReserved();
        if (available < 0) {
            throw new IllegalArgumentException("预占超过库存 " + product.getSkuId());
        }
        long totalFen = (long) offer.getPriceFen() + offer.getShippingFen();
        Map<String, String> attributes = new LinkedHashMap<>();
        for (SpecField field : template.getFields()) {
            String value = product.getAttributes().getOrDefault(field.getKey(), "").trim();
            if (!value.isEmpty()) {
                attributes.put(field.getKey(), value);
            }
        }
        return new VariantVO(product.getSkuId(), attributes, totalFen, available);
    }

    /** 电脑列表与软件核对使用相同的系统和硬件资料。 */
    private ComputerVO buildComputer(Product product, VariantVO variant) {
        Map<String, String> row = product.getAttributes();
        return ComputerVO.builder()
                .skuId(product.getSkuId())
                .family(row.get("family"))
                .form(row.get("form"))
                .os(row.get("os"))
                .cpu(row.get("cpu"))
                .gpu(row.get("gpu"))
                .ramGb(number(row, "ram_gb"))
                .ssd(row.get("ssd_label"))
                .weightG(number(row, "weight_g"))
                .totalFen(variant.getTotalFen())
                .available(variant.getAvailable())
                .build();
    }

    /** 建立唯一索引，避免重复的品类、款式或字段相互覆盖。 */
    private <T> Map<String, T> index(List<T> rows, Function<T, String> key) {
        Map<String, T> result = new HashMap<>();
        for (T row : rows) {
            String id = key.apply(row);
            if (id == null || id.isBlank() || result.putIfAbsent(id, row) != null) {
                throw new IllegalArgumentException("空或重复标识 " + id);
            }
        }
        return result;
    }

    private <T> T require(Map<String, T> map, String key) {
        T value = map.get(key);
        if (value == null) {
            throw new IllegalArgumentException("关联数据缺失 " + key);
        }
        return value;
    }
}
