package com.salegent.service.impl;

import com.salegent.dto.ProductRankingDTO;
import com.salegent.entity.SpecTemplate;
import org.springframework.web.server.ResponseStatusException;

import java.math.BigDecimal;
import java.text.Normalizer;
import java.util.*;
import java.util.regex.Pattern;

import static org.springframework.http.HttpStatus.BAD_REQUEST;

/** 可比较的显式排序。每次查询独享一个累加器，最多保留三个不同组的代表。 */
final class CatalogRanking {
    private static final Pattern SPACES = Pattern.compile("(?U)\\s+");
    private static final Pattern NUMBER = Pattern.compile("-?[0-9]{1,9}(?:[.][0-9]{1,6})?");
    private static final Pattern CAPACITY = Pattern.compile("([0-9]{1,6}(?:[.][0-9]{1,3})?)\\s*([GT]B)");
    private static final Set<String> KINDS = Set.of("INTEGER", "NUMBER", "CAPACITY");
    private record Key(String kind, boolean descending) {}
    private record Row(String sku, String group, BigDecimal[] scores) {}

    private final List<String> paths = new ArrayList<>();
    private final List<Key> keys = new ArrayList<>();
    private final List<Row> best = new ArrayList<>();
    private final String mode;
    private final int k;
    private int matched;
    private int comparable;

    CatalogRanking(SpecTemplate template, ProductRankingDTO request) {
        mode = request.diversity();
        k = request.limit();
        var orders = request.preferences();
        if (template == null || k < 1 || k > 3 || mode == null || !Set.of("spu","brand","none").contains(mode)
                || orders == null || orders.isEmpty() || orders.size() > 12) {
            throw new ResponseStatusException(BAD_REQUEST, "请检查排序字段、数量和分组方式");
        }
        var fields = new HashMap<String,String>();
        for (var field : template.getFields()) {
            if (field.isFilterable() && KINDS.contains(field.getDataType())) fields.put(field.getKey(), field.getDataType());
        }
        fields.put("price", "PRICE");
        for (var order : orders) {
            if (order == null || !fields.containsKey(order.field())
                    || !("min".equals(order.direction()) || "max".equals(order.direction()))) {
                throw new ResponseStatusException(BAD_REQUEST, "仅可按公开数值字段排序，每项一次");
            }
            String kind = fields.remove(order.field());
            if (!"PRICE".equals(kind)) paths.add("$." + order.field());
            keys.add(new Key(kind, "max".equals(order.direction())));
        }
    }

    List<String> paths() { return List.copyOf(paths); }
    int matched() { return matched; }
    int comparable() { return comparable; }
    List<String> skus() { return best.stream().map(Row::sku).toList(); }

    private static BigDecimal value(String kind, String raw) {
        if (raw == null) return null;
        if ("CAPACITY".equals(kind)) {
            var m = CAPACITY.matcher(Normalizer.normalize(raw, Normalizer.Form.NFKC).strip().toUpperCase(Locale.ROOT));
            if (!m.matches()) return null;
            var size = new BigDecimal(m.group(1));
            if (size.signum() <= 0) return null;
            return "TB".equals(m.group(2)) ? size.movePointRight(3) : size;
        }
        if (!NUMBER.matcher(raw).matches()) return null;
        var n = new BigDecimal(raw);
        if ("INTEGER".equals(kind) && (n.signum() <= 0 || n.stripTrailingZeros().scale() > 0)) return null;
        return n;
    }

    private static int compare(Row a, Row b) {
        int cmp = Arrays.compare(a.scores(), b.scores());
        return cmp != 0 ? cmp : a.sku().compareTo(b.sku());
    }

    void accept(String sku, String model, String brand, long totalFen, String[] projected) {
        if (projected.length != paths.size()) throw new IllegalStateException("商品排序投影列数不匹配");
        matched++;
        String group = switch (mode) {
            case "spu" -> model;
            case "brand" -> brand == null ? "" : SPACES.matcher(
                    Normalizer.normalize(brand, Normalizer.Form.NFKC).toLowerCase(Locale.ROOT)).replaceAll(" ").trim();
            default -> sku;
        };
        if (group == null || group.isBlank()) return;
        BigDecimal[] scores = new BigDecimal[keys.size()];
        int column = 0;
        for (int i = 0; i < keys.size(); i++) {
            Key key = keys.get(i);
            var n = "PRICE".equals(key.kind()) ? BigDecimal.valueOf(totalFen) : value(key.kind(), projected[column++]);
            if (n == null) return;
            scores[i] = key.descending() ? n.negate() : n;
        }
        comparable++;
        Row next = new Row(sku, group, scores);
        if (best.size() == k && compare(next, best.get(k-1)) >= 0) return;
        for (int i = 0; i < best.size(); i++) {
            if (!best.get(i).group().equals(group)) continue;
            if (compare(next, best.get(i)) >= 0) return;
            best.remove(i);
            break;
        }
        int pos = 0;
        while (pos < best.size() && compare(next, best.get(pos)) > 0) pos++;
        best.add(pos, next);
        if (best.size() > k) best.remove(k);
    }
}
