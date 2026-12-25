package com.salegent.service.impl;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.dto.*;
import com.salegent.entity.*;
import com.salegent.mapper.*;
import com.salegent.service.ProductEditService;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.multipart.MultipartFile;
import org.springframework.web.server.ResponseStatusException;
import javax.imageio.*;
import javax.imageio.stream.MemoryCacheImageInputStream;
import java.io.*;
import java.math.BigDecimal;
import java.util.*;
import static org.springframework.http.HttpStatus.*;

/** 一次保存一个 SPU。资料版本负责并发冲突，数据库事务保证图片、配置和初始报价一起提交。 */
@Service
@Profile("mysql")
@RequiredArgsConstructor
public class ProductEditServiceImpl implements ProductEditService {
    private final ProductMapper catalog;
    private final ProductEditMapper mapper;
    private final ObjectMapper json;

    @Transactional
    @Override
    public void save(ProductSaveDTO form, List<MultipartFile> files, boolean create) {
        checkId(form.getSpuId());
        form.setName(required(form.getName(), 200, "商品名称"));
        form.setBrand(required(form.getBrand(), 100, "品牌"));
        check(form.getVariants() != null && !form.getVariants().isEmpty()
                && form.getVariants().size() <= 32, "每款商品需有 1 到 32 个配置");
        try {
            CatalogDefinitionDTO definition = catalog.getDefinition();
            Category category = definition.getCategories().stream()
                    .filter(c -> c.getId().equals(form.getCategory())).findFirst()
                    .orElseThrow(() -> new ResponseStatusException(BAD_REQUEST, "请选择有效品类"));
            ProductModel old = definition.getModels().stream()
                    .filter(m -> m.getId().equals(form.getSpuId())).findFirst().orElse(null);
            if (create && old != null) throw new ResponseStatusException(CONFLICT, "商品编号已存在");
            if (!create && old == null) throw new ResponseStatusException(NOT_FOUND, "商品不存在");
            String images = json.writeValueAsString(saveImages(form.getImages(), files, old));
            if (create) {
                mapper.insertProduct(form, images);
            } else if (mapper.updateProduct(form, images) != 1) {
                throw new ResponseStatusException(CONFLICT, "资料已变更或品类不匹配，请刷新列表后重新编辑");
            }
            saveVariants(form, definition.getTemplates().get(category.getTemplate()), create);
            if (mapper.invalidateCatalog() != 1) throw new IllegalStateException("缺少商品目录版本");
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /** 已有配置只能修改规格。追加配置先下架，避免正在销售的商品立即展示未核对的配置。 */
    private void saveVariants(ProductSaveDTO form, SpecTemplate template, boolean create) throws IOException {
        String spu = form.getSpuId();
        Set<String> existing = new HashSet<>(mapper.listSkuIds(spu));
        Set<String> ids = new HashSet<>();
        Set<Map<String, Object>> specs = new HashSet<>();
        int position = existing.size();
        for (var item : form.getVariants()) {
            check(item != null && item.getAttributes() != null, "请填写配置参数");
            String sku = item.getSkuId();
            checkId(sku);
            check(ids.add(sku), "配置编号重复");
            var values = AttributeRules.normalize(template, item.getAttributes());
            check(specs.add(Map.copyOf(values)), "同款商品的配置参数不能完全相同");
            values.put("form", form.getCategory());
            values.put("family", form.getName());
            String attributes = json.writeValueAsString(values);
            if (existing.remove(sku)) {
                check(item.getStock() == null && item.getPrice() == null && item.getShipping() == null,
                        "不能通过资料编辑修改已有报价或库存");
                mapper.updateSku(sku, spu, attributes);
            } else {
                check(item.getStock() != null && item.getStock().matches("[0-9]{1,9}"), "库存应为非负整数");
                mapper.insertSku(sku, spu, attributes, ++position, create ? 1 : 0);
                mapper.insertPrice(sku, cents(item.getPrice(), true), cents(item.getShipping(), false));
                mapper.insertInventory(sku, Integer.parseInt(item.getStock()));
            }
        }
        check(existing.isEmpty(), "已有配置不能删除或改号，可在上下架页面停用");
    }

    /** 表单只能保留本商品原图，或引用此次提交的文件序号。 */
    private List<String> saveImages(List<String> refs, List<MultipartFile> files, ProductModel old) {
        check(refs != null && !refs.isEmpty() && refs.size() <= 4, "请选择 1 到 4 张图片");
        List<String> paths = new ArrayList<>();
        int next = 0;
        for (String ref : refs) {
            if (("upload:" + next).equals(ref) && next < files.size()) {
                ProductImage image = readImage(files.get(next++));
                mapper.insertImage(image);
                paths.add("/api/media/products/" + image.getImageId());
            } else {
                check(ref != null && old != null && old.getImages().contains(ref) && !paths.contains(ref),
                        "请重新选择商品图片");
                paths.add(ref);
            }
        }
        check(next == files.size(), "图片数量不匹配");
        return paths;
    }

    private ProductImage readImage(MultipartFile file) {
        check(!file.isEmpty() && file.getSize() <= 2097152, "单张图片需在 2 MB 以内");
        try {
            byte[] bytes = file.getBytes();
            try (var input = new MemoryCacheImageInputStream(new ByteArrayInputStream(bytes))) {
                var readers = ImageIO.getImageReaders(input);
                check(readers.hasNext(), "无法识别图片");
                ImageReader reader = readers.next();
                try {
                    String format = reader.getFormatName().toLowerCase(Locale.ROOT);
                    check(Set.of("png", "jpeg").contains(format), "仅支持 PNG 和 JPEG");
                    reader.setInput(input);
                    check((long) reader.getWidth(0) * reader.getHeight(0) <= 12000000, "图片不能超过 1200 万像素");
                    reader.read(0);
                    return new ProductImage(UUID.randomUUID().toString(), "image/" + format, bytes);
                } finally {
                    reader.dispose();
                }
            }
        } catch (IOException | IllegalArgumentException ex) {
            throw new ResponseStatusException(BAD_REQUEST, "无法解码图片");
        }
    }

    private int cents(String value, boolean price) {
        check(value != null && value.matches("[0-9]{1,8}([.][0-9]{1,2})?"), "金额最多保留两位小数");
        long fen = new BigDecimal(value).movePointRight(2).longValueExact();
        check(fen <= Integer.MAX_VALUE && (!price || fen > 0), "金额超出范围或售价为零");
        return (int) fen;
    }

    private String required(String value, int max, String label) {
        check(value != null && !value.isBlank() && value.strip().length() <= max, "请检查" + label);
        return value.strip();
    }

    private void checkId(String id) {
        check(id != null && id.matches("[A-Z0-9][A-Z0-9-]{0,63}"), "编号限 64 位大写字母、数字和中划线，首位不能为中划线");
    }

    private void check(boolean valid, String message) {
        if (!valid) throw new ResponseStatusException(BAD_REQUEST, message);
    }
}
