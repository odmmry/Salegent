package com.salegent.vo;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 兼容性结论、资料来源和核对日期。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class CompatibilityVO {

    private String status;
    private String source;
    private String reviewedOn;
}
