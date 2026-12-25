package com.salegent.entity;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import java.util.List;
import lombok.NoArgsConstructor;

/** 公开参数，控制显示名称、单位和筛选开关。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class SpecField {

    private String key;
    private String label;
    private String unit;
    private boolean filterable;
    private boolean required;
    @Builder.Default private String dataType = "STRING";
    @Builder.Default private List<String> options = List.of();

    public List<String> operators() {
        if (!filterable) return List.of();
        return switch (dataType) {
            case "CAPACITY", "NUMBER", "INTEGER" -> List.of("eq", "gt", "gte", "lt", "lte");
            case "STRING" -> List.of("eq", "contains", "starts_with", "not_starts_with");
            case "ENUM" -> List.of("eq", "in");
            case "BOOLEAN" -> List.of("eq");
            default -> List.of();
        };
    }
}
