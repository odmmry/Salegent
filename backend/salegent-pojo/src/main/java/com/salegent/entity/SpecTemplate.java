package com.salegent.entity;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import java.util.List;

/** 品类的公开参数清单。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class SpecTemplate {

    private List<SpecField> fields;
}
