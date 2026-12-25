package com.salegent.service.impl;

import com.salegent.dto.AttributeFilter;
import com.salegent.dto.AttributePredicate;
import com.salegent.entity.SpecField;
import com.salegent.entity.SpecTemplate;
import org.springframework.web.server.ResponseStatusException;
import java.math.BigDecimal;
import java.util.*;
import static org.springframework.http.HttpStatus.BAD_REQUEST;

/** 录入与搜索共享同一份类型定义。JSON 路径只从已登记的属性构造。 */
public final class AttributeRules {
    private AttributeRules() {}


    static Map<String,Object> normalize(SpecTemplate template, Map<String,String> input) {
        Map<String,Object> result = new LinkedHashMap<>();
        var keys = new HashSet<String>();
        for (SpecField f : template.getFields()) {
            keys.add(f.getKey());
            String raw = input.getOrDefault(f.getKey(), "");
            check(raw!=null && raw.length()<=200, "参数无效 " + f.getLabel());
            String value = raw.strip();
            if (value.isEmpty()) {
                check(!f.isRequired(), "请填写" + f.getLabel());
                result.put(f.getKey(), ""); // JSON_MERGE_PATCH 更新时也要清掉旧选项。
                continue;
            }
            Object typed = switch (f.getDataType()) {
                case "CAPACITY" -> {
                    String label = java.text.Normalizer.normalize(value, java.text.Normalizer.Form.NFKC)
                            .toUpperCase(Locale.ROOT).replaceAll("\\s+(?=[GT]B$)", "");
                    check(label.matches("[0-9]{1,6}([.][0-9]{1,3})?[GT]B")
                            && new BigDecimal(label.substring(0,label.length()-2)).signum()>0,
                            "请填写单个容量，如 512GB 或 1TB");
                    yield label;
                }
                case "INTEGER", "NUMBER" -> number(f,value,true);
                case "BOOLEAN" -> {
                    check(Set.of("true","false").contains(value), "请检查" + f.getLabel());
                    yield Boolean.valueOf(value);
                }
                case "ENUM" -> {
                    check(f.getOptions().contains(value), "选项无效 " + f.getLabel());
                    yield value;
                }
                default -> value;
            };
            result.put(f.getKey(),typed);
        }
        check(keys.containsAll(input.keySet()), "配置包含未知字段");
        return result;
    }

    static List<AttributePredicate> resolve(SpecTemplate template, List<AttributeFilter> filters) {
        check(template!=null && filters!=null && filters.size()<=12, "请检查品类和筛选条件数量");
        Map<String,SpecField> allowed = new HashMap<>();
        for (var f : template.getFields()) if (f.isFilterable()) allowed.put(f.getKey(), f);
        List<AttributePredicate> result = new ArrayList<>();
        for (var filter : filters) {
            check(filter!=null && allowed.containsKey(filter.field()), "属性未开放筛选");
            SpecField f = allowed.get(filter.field());
            String op = filter.operator();
            check(op!=null && f.operators().contains(op), "不支持的比较方式 " + f.getLabel());
            Object raw = filter.value();
            boolean numeric = Set.of("NUMBER","INTEGER","CAPACITY").contains(f.getDataType());
            List<String> values = new ArrayList<>();
            if (numeric) {
                check(raw instanceof Number, "需要数值 " + f.getLabel());
                values.add(number(f,raw.toString(),false).toPlainString());
            } else if ("BOOLEAN".equals(f.getDataType())) {
                check(raw instanceof Boolean, "需要布尔值 " + f.getLabel());
                values.add(raw.toString());
            } else {
                check(raw!=null && ("in".equals(op) == (raw instanceof List<?>)), "请检查筛选值");
                List<?> choices = raw instanceof List<?> list ? list : List.of(raw);
                check(!choices.isEmpty() && choices.size()<=32, "筛选值数量无效");
                for (Object v : choices) {
                    check(v instanceof String s && !s.isBlank() && s.length()<=200 &&
                            (!"ENUM".equals(f.getDataType()) || f.getOptions().contains(s)), "选项无效 " + f.getLabel());
                    values.add(v.toString());
                }
            }
            result.add(new AttributePredicate("$."+f.getKey(),op,numeric,"CAPACITY".equals(f.getDataType()),values));
        }
        return result;
    }

    private static BigDecimal number(SpecField field, String value, boolean writing) {
        check(value.matches("-?[0-9]{1,9}([.][0-9]{1,6})?"), field.getLabel()+"应为有效数值，最多六位小数");
        var n = new BigDecimal(value).stripTrailingZeros();
        if ("INTEGER".equals(field.getDataType()))
            check(n.scale()<=0 && (!writing || n.signum()>0), field.getLabel()+"应为正整数");
        return n.scale()<0 ? n.setScale(0) : n;
    }

    private static void check(boolean ok, String message) {
        if (!ok) throw new ResponseStatusException(BAD_REQUEST,message);
    }
}
