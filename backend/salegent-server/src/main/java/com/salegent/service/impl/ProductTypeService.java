package com.salegent.service.impl;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.dto.ProductTypeDTO;
import com.salegent.mapper.ProductEditMapper;
import com.salegent.mapper.ProductTypeMapper;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import java.util.*;
import org.springframework.web.server.ResponseStatusException;
import static org.springframework.http.HttpStatus.*;

@Service
@Profile("mysql")
@RequiredArgsConstructor
public class ProductTypeService {
    private final ProductTypeMapper types;
    private final ProductEditMapper products;
    private final ObjectMapper json;

    /** 仅新增。复用属性不允许覆盖其他品类的单位、枚举和含义，冲突时整次回滚。 */
    @Transactional
    public void create(ProductTypeDTO type) {
        valid(code(type.id()) && !type.id().equals("computer") && text(type.label(), 40), "请检查品类编号及名称");
        valid(type.fields()!=null && !type.fields().isEmpty() && type.fields().size()<=40, "请设置 1 到 40 个属性");
        var used = new HashSet<String>();
        try {
            types.addType(type.id());
            types.addCategory(type);
            for (var field : type.fields()) {
                valid(field!=null && code(field.key()) && used.add(field.key()), "属性代码不合法或重复");
                if (field.dataType()!=null) {
                    validateDefinition(field);
                    types.define(field, json.valueToTree(field.options()==null ? List.of() : field.options()).toString());
                } else {
                    valid(field.label()==null && field.unit()==null && field.options()==null, "复用属性不能覆盖定义");
                }
                types.link(type.id(),field,used.size());
            }
            if (products.invalidateCatalog()!=1) throw new IllegalStateException("缺少商品目录版本");
        } catch (DuplicateKeyException ex) {
            throw new ResponseStatusException(CONFLICT, "品类或属性代码已存在，已有属性请直接复用");
        } catch (DataIntegrityViolationException ex) {
            throw new ResponseStatusException(BAD_REQUEST, "请检查关联属性是否已经定义");
        }
    }

    private static boolean code(String value) {
        return value!=null && value.matches("[a-z][a-z0-9_]{0,47}")
                && !Set.of("constructor","prototype","form","family","price","stock","sku","source_id","evidence_level","budget_yuan","balanced").contains(value);
    }

    private static boolean text(String s, int max) {
        return s!=null && !s.isBlank() && s.equals(s.strip()) && s.length()<=max && s.chars().noneMatch(Character::isISOControl);
    }

    private static void validateDefinition(ProductTypeDTO.Field f) {
        valid(text(f.label(),40) && Set.of("STRING","BOOLEAN","NUMBER","INTEGER","ENUM","CAPACITY").contains(f.dataType()), "属性名称或类型不合法");
        valid(f.unit()==null || f.unit().isEmpty() || (Set.of("NUMBER","INTEGER").contains(f.dataType()) && text(f.unit(),16)), "请检查数值单位");
        List<String> values = f.options();
        if ("ENUM".equals(f.dataType())) {
            valid(values!=null && !values.isEmpty() && values.size()<=32 && values.stream().allMatch(v->text(v,40))
                    && new HashSet<>(values).size()==values.size(), "请填写 1 到 32 个不同的枚举值");
        } else valid(values==null || values.isEmpty(), "仅枚举允许设置可选值");
    }

    private static void valid(boolean ok, String message) {
        if (!ok) throw new ResponseStatusException(BAD_REQUEST,message);
    }
}
