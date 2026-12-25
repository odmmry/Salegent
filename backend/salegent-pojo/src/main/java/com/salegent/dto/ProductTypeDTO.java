package com.salegent.dto;

import java.util.List;

/** 复用已有属性时只传 key 和关联开关，新属性同时提供定义。 */
public record ProductTypeDTO(String id, String label, List<Field> fields) {
    public record Field(String key, boolean required, boolean filterable,
                        String label, String dataType, String unit, List<String> options) {}
}
